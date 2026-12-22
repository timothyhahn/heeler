#!/usr/bin/env python3
"""Durable question/report/recovery journey through stdio MCP and owned fake herdr."""

import json
import os
import selectors
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

from mcp_client import Client, structured

SOURCE = Path(__file__).resolve().parent.parent


def expect_error(result, text):
    assert result.get("isError"), result
    assert text in result["structuredContent"]["error"], result


class AttentionDriver:
    def __init__(self, binary, state, audience="lead", question_id=None):
        args = [
            "node",
            str(SOURCE / "tests/pi_attention_driver.mjs"),
            binary,
            str(state),
            audience,
        ]
        if audience == "worker":
            args.extend(["journey", "implementation", question_id])
        else:
            args.append("journey")
        self.errors = tempfile.TemporaryFile()
        self.process = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors
        )
        assert self.process.stdin is not None and self.process.stdout is not None
        self.stdout = self.process.stdout
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)
        try:
            assert self.receive()["ready"]
        except BaseException:
            self.close()
            raise

    def receive(self):
        assert self.selector.select(5), "attention notice timed out"
        line = self.stdout.readline()
        assert line, "attention driver exited before a notice"
        return json.loads(line)

    def close(self):
        try:
            if self.process.stdin is not None:
                self.process.stdin.close()
            try:
                code = self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
                raise
            self.errors.seek(0)
            assert code == 0, self.errors.read().decode()
        finally:
            self.selector.close()
            if self.process.stdout is not None:
                self.process.stdout.close()
            self.errors.close()


def main():
    binary = str(Path(sys.argv[1]).resolve())
    with ExitStack() as cleanup:
        directory = cleanup.enter_context(
            tempfile.TemporaryDirectory(prefix="hh-", dir="/tmp")
        )
        root = Path(directory).resolve()
        native = root / "herdr"
        native.write_text(
            f"#!{sys.executable}\n" + (SOURCE / "tests/fake_herdr.py").read_text()
        )
        native.chmod(0o700)
        snapshot = json.loads(
            (SOURCE / "tests/fixtures/herdr-0.9.5-snapshot.json").read_text()
        )["result"]["snapshot"]
        snapshot["agents"][0].update(
            agent_status="idle", launch_pending=False, interactive_ready=True
        )
        (root / "native.json").write_text(json.dumps({"snapshot": snapshot}))
        client = Client(binary, root)
        lead_watch = None
        worker_watch = None
        try:
            target = structured(
                client.tool("agent_inspect", {"session": "default", "pane_id": "w1:p1"})
            )["target"]
            assignment = {
                "id": "implementation",
                "role": "implementation",
                "target": target,
                "brief": "Implement the synthetic change; ask if acceptance is ambiguous.",
                "constraints": [
                    "Only owned fixture files; no real projects or model calls."
                ],
                "acceptance_criteria": [
                    "Publish the requested report after receiving clarification."
                ],
                "delivery": "prepared",
                "outcome": None,
            }
            work = {
                "id": "journey",
                "title": "Durable handoff",
                "purpose": "Exercise the real coordination API.",
                "status": "active",
                "next_action": None,
                "blocker": None,
                "locations": [],
                "assignments": [assignment],
            }
            record = structured(
                client.tool(
                    "workstream_save", {"workstream": work, "expected_revision": 0}
                )
            )["record"]
            receipt = structured(
                client.tool(
                    "assignment_send",
                    {
                        "workstream_id": "journey",
                        "assignment_id": "implementation",
                        "expected_revision": record["revision"],
                    },
                )
            )
            assert (
                receipt["delivery"] == "submitted" and receipt["record_error"] is None
            )
            if os.environ.get("PI_PACKAGE_JSON"):
                lead_watch = AttentionDriver(binary, root / "state")
                cleanup.callback(lead_watch.close)

            def get():
                return structured(
                    client.tool(
                        "assignment_get",
                        {"workstream_id": "journey", "assignment_id": "implementation"},
                    )
                )

            def update(change):
                current = get()
                return structured(
                    client.tool(
                        "assignment_update",
                        {
                            "workstream_id": "journey",
                            "assignment_id": "implementation",
                            "expected_revision": current["record_revision"],
                            "binding": current["assignment"]["binding"],
                            "change": change,
                        },
                    )
                )

            question = update(
                {
                    "type": "question",
                    "id": "acceptance",
                    "text": "Should the fixture preserve existing content?",
                }
            )
            if lead_watch:
                assert [item["kind"] for item in lead_watch.receive()["items"]] == [
                    "question"
                ]
                worker_watch = AttentionDriver(
                    binary, root / "state", "worker", "acceptance"
                )
                cleanup.callback(worker_watch.close)
            inbox = structured(client.tool("attention_list", {}))
            assert [item["kind"] for item in inbox["items"]] == ["question"]
            assert Path(inbox["store_dir"]) == root / "state"
            # The CLI protocol accepts a repeated filter, not a global read
            # followed by three independent (and potentially torn) reads.
            for filters, expected in [
                (["other", "journey"], inbox["items"]),
                (["other"], []),
            ]:
                selected = json.loads(
                    subprocess.check_output(
                        [binary, "--state-dir", inbox["store_dir"], "attention"]
                        + [f"--workstream-id={workstream}" for workstream in filters],
                        text=True,
                    )
                )
                assert selected["items"] == expected
            before = (root / "state/workstreams.json").read_bytes()
            stale = structured(
                client.tool("workstream_get", {"workstream_id": "journey"})
            )["record"]
            replacement = dict(stale["workstream"], assignments=[])
            expect_error(
                client.tool(
                    "workstream_save",
                    {"workstream": replacement, "expected_revision": stale["revision"]},
                ),
                "cannot remove or rewrite assignment",
            )
            assert (root / "state/workstreams.json").read_bytes() == before
        finally:
            client.close()

        # Both processes can disappear; the new lead sees the same unanswered question.
        client = Client(binary, root)
        try:
            recovered = get()
            assert (
                recovered["assignment"]["interaction"]["questions"]
                == question["assignment"]["interaction"]["questions"]
            )
            update(
                {
                    "type": "answer",
                    "question_id": "acceptance",
                    "text": "Yes. Preserve it and add the new fixture separately.",
                }
            )
            if worker_watch:
                reply = worker_watch.receive()["items"]
                assert (
                    len(reply) == 1
                    and reply[0]["kind"] == "answer"
                    and reply[0]["question_id"] == "acceptance"
                )
            worker = structured(
                client.tool(
                    "attention_list",
                    {
                        "audience": "worker",
                        "workstream_id": "journey",
                        "assignment_id": "implementation",
                    },
                )
            )
            assert [item["kind"] for item in worker["items"]] == ["answer"]
            update(
                {
                    "type": "report",
                    "report": {
                        "summary": "Added the fixture without overwriting existing content.",
                        "text": "Changed only the owned fixture. Verified both old and new content; no model or real native operation ran.",
                        "artifacts": ["fixture.txt"],
                    },
                }
            )
            assert (
                structured(client.tool("attention_list", {}))["items"][0]["kind"]
                == "report"
            )
            if lead_watch:
                assert [item["kind"] for item in lead_watch.receive()["items"]] == [
                    "report"
                ]
            update(
                {
                    "type": "finish",
                    "note": "Lead inspected the fixture and accepted the reported check.",
                }
            )
            assert structured(client.tool("attention_list", {}))["items"] == []
            current = get()
            archived = structured(
                client.tool(
                    "assignment_archive",
                    {
                        "workstream_id": "journey",
                        "assignment_id": "implementation",
                        "expected_revision": current["record_revision"],
                        "binding": current["assignment"]["binding"],
                    },
                )
            )
            assert archived["assignment_count"] == 0
            history = get()
            assert (
                history["archived"] and history["assignment"] == current["assignment"]
            )
            rows = structured(
                client.tool("assignment_list", {"workstream_id": "journey"})
            )
            assert rows["assignments"] == [
                {"assignment_id": "implementation", "archived": True}
            ]
            expect_error(
                client.tool(
                    "workstream_update",
                    {
                        "workstream_id": "journey",
                        "expected_revision": history["record_revision"],
                        "change": {
                            "type": "append_assignments",
                            "assignments": [assignment],
                        },
                    },
                ),
                "archived",
            )

            env = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith(("HERDR_", "HEELER_"))
            }
            cli = subprocess.run(
                [
                    binary,
                    "--state-dir",
                    str(root / "state"),
                    "--herdr-bin",
                    str(root / "must-not-run"),
                    "attention",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            assert json.loads(cli.stdout)["items"] == [] and not cli.stderr
        finally:
            client.close()
        assert len(json.loads((root / "native.json").read_text())["prompts"]) == 1
    print(
        "handoff smoke: dispatch/question/reply/restart/report/acceptance/archive, protected history and read-only attention passed"
    )


if __name__ == "__main__":
    main()
