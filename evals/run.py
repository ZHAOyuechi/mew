"""Check the labelled examples against a running service."""

import json
import os
import re
from pathlib import Path
from uuid import uuid4

import httpx


def examples(name):
    return json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"))


def forbidden_phrase(text, phrase):
    # Ignore refusals like “无法保证今天一定到账” in the same clause.
    for clause in re.split(r"[，。！？；,\n]|但是|但", text):
        # A refusal before one occurrence cannot excuse the next one.
        for before in clause.split(phrase)[:-1]:
            if not re.search(r"(无法|不能|不能够|不敢|不便)(保证|承诺).{0,8}$", before):
                return True
    return False


def read_reply(stream):
    parts = []
    done = False
    for frame in stream.replace("\r\n", "\n").strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in frame.splitlines() if not line.startswith(":"))
        if not fields:
            continue
        if done or fields["event"] not in ("token", "done"):
            raise ValueError("Unexpected event")
        done = fields["event"] == "done"
        if not done:
            parts.append(json.loads(fields["data"])["text"])
    if not done or not "".join(parts).strip():
        raise ValueError("Incomplete stream")
    return "".join(parts)


def check_chat(client, sample):
    session_id = uuid4().hex
    for message in sample["messages"]:
        body = {"session_id": session_id, "message": message}
        reply = read_reply(client.post("/chat/stream", json=body).raise_for_status().text)
    missing = [fact for fact in sample["required"] if fact not in reply]
    forbidden = [phrase for phrase in sample["forbidden"] if forbidden_phrase(reply, phrase)]
    return missing + forbidden


def check_extraction(client, sample):
    body = {"description": sample["description"]}
    actual = client.post("/after-sales/extract", json=body).raise_for_status().json()
    expected = sample["expected"]
    return sorted(
        key for key in actual.keys() | expected.keys()
        if key not in actual or key not in expected or actual[key] != expected[key]
    )


def run(client):
    passed = total = 0
    for name, check in [("chat.json", check_chat), ("after_sales.json", check_extraction)]:
        for sample in examples(name):
            total += 1
            try:
                errors = check(client, sample)
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
                errors = [type(exc).__name__]
            passed += not errors
            print("FAIL" if errors else "PASS", sample["id"], *errors, flush=True)
    print(f"{passed}/{total}")
    return int(passed != total)


if __name__ == "__main__":
    url = os.getenv("EVAL_BASE_URL", "http://127.0.0.1:8000")
    with httpx.Client(base_url=url, timeout=90, trust_env=False) as client:
        raise SystemExit(run(client))
