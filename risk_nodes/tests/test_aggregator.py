import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from eth_account import Account

from nodes import aggregator
from nodes.aggregator import NodeEndpoint, collect_assessments, load_endpoints
from nodes.node import process_node
from tests.test_node import sample_payload

ACCOUNTS = [Account.create() for _ in range(4)]


def honest(index, payload):
    return process_node(f"node{index + 1}", payload, ACCOUNTS[index].key.hex())


@contextmanager
def running_nodes(*behaviours):
    """
    Four small HTTP nodes. A behaviour gets (index, payload) and returns the
    answer as a dict, or as (status, body). None stands for a node that is down.
    """
    servers = []
    endpoints = []

    for index in range(4):
        behaviour = behaviours[index] if index < len(behaviours) else honest

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self, index=index, behaviour=behaviour):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                answer = behaviour(index, json.loads(body))
                status, content = (
                    answer
                    if isinstance(answer, tuple)
                    else (200, json.dumps(answer).encode())
                )
                try:
                    self.send_response(status)
                    if status == 302:
                        self.send_header("Location", content.decode())
                    self.end_headers()
                    self.wfile.write(content)
                except OSError:
                    pass  # The aggregator hung up first.

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server.block_on_close = False
        url = f"http://127.0.0.1:{server.server_port}"
        endpoints.append(NodeEndpoint(f"node{index + 1}", url, ACCOUNTS[index].address))
        if behaviour is None:
            server.server_close()
            continue
        threading.Thread(
            target=server.serve_forever, args=(0.01,), daemon=True
        ).start()
        servers.append(server)

    try:
        yield endpoints
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def collect(*behaviours, quorum=3, timeout=2.0):
    with running_nodes(*behaviours) as endpoints:
        return collect_assessments(sample_payload(), quorum, endpoints, timeout)


def test_all_nodes_answer():
    result = collect()

    assert result["collected"] == 4
    assert result["node_errors"] == []
    assert result["signers"] == [account.address for account in ACCOUNTS]
    assert [item["node_id"] for item in result["node_results"]] == [
        "node1", "node2", "node3", "node4",
    ]


@pytest.mark.parametrize("position", range(4))
def test_one_node_down_still_reaches_quorum(position):
    behaviours = [honest] * 4
    behaviours[position] = None

    result = collect(*behaviours)

    assert result["collected"] == 3
    assert result["node_errors"] == [
        {"node_id": f"node{position + 1}", "error": "unreachable"}
    ]
    assert ACCOUNTS[position].address not in result["signers"]


def test_two_nodes_down_miss_the_quorum():
    with pytest.raises(RuntimeError, match="Quorum not reached: 2/3.*node1: unreachable"):
        collect(None, None)


def test_quorum_of_four_needs_every_node():
    with pytest.raises(RuntimeError, match="Quorum not reached: 3/4"):
        collect(None, quorum=4)


def test_slow_node_is_left_out():
    def slow(index, payload):
        time.sleep(3)
        return honest(index, payload)

    start = time.monotonic()
    result = collect(slow, timeout=0.5)

    assert time.monotonic() - start < 2.5
    assert result["collected"] == 3
    assert result["node_errors"] == [{"node_id": "node1", "error": "timed out"}]


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ((500, b"boom"), "answered with HTTP 500"),
        ((302, b"http://127.0.0.1:1/"), "answered with HTTP 302"),
        ((200, b"not json"), "sent no valid JSON"),
        ((200, b"[]"), "sent an incomplete assessment"),
        ((200, b'{"assessment": {}}'), "sent an incomplete assessment"),
        ((200, b" " * 100_000), "response is too large"),
    ],
)
def test_unusable_answers_count_as_a_failed_node(answer, error):
    result = collect(lambda index, payload: answer)

    assert result["collected"] == 3
    assert result["node_errors"] == [{"node_id": "node1", "error": error}]


@pytest.mark.parametrize("position", [0, 3])
def test_different_assessment_is_rejected(position):
    def disagrees(index, payload):
        payload["features"]["account_age_days"] = 1
        return honest(index, payload)

    behaviours = [honest] * 4
    behaviours[position] = disagrees

    with pytest.raises(RuntimeError, match="different assessment"):
        collect(*behaviours)


def test_different_digest_is_rejected():
    def other_digest(index, payload):
        return {**honest(index, payload), "message_hash": "ab" * 32}

    with pytest.raises(RuntimeError, match="node1 signed a different digest"):
        collect(other_digest)


def test_signature_for_another_oracle_is_rejected():
    def other_oracle(index, payload):
        digest = honest(index, payload)["message_hash"]
        payload["intent"]["oracle_address"] = "0x" + "44" * 20
        return {**honest(index, payload), "message_hash": digest}

    with pytest.raises(RuntimeError, match="Invalid signature from node2"):
        collect(honest, other_oracle)


def test_another_intent_is_rejected_even_when_all_nodes_agree():
    def other_intent(index, payload):
        payload["intent"]["intent_id"] = 2
        return honest(index, payload)

    with pytest.raises(RuntimeError, match="node1 assessed a different intent"):
        collect(*[other_intent] * 4)


def test_unknown_signer_is_rejected():
    def stranger(index, payload):
        return process_node("node2", payload, Account.create().key.hex())

    with pytest.raises(RuntimeError, match="Invalid signature from node2"):
        collect(honest, stranger)


def test_key_of_another_node_is_rejected():
    with pytest.raises(RuntimeError, match="Invalid signature from node2"):
        collect(honest, lambda index, payload: honest(0, payload))


def test_duplicate_signer_is_rejected():
    with running_nodes(honest, lambda index, payload: honest(0, payload)) as endpoints:
        endpoints[1] = NodeEndpoint("node2", endpoints[1].url, ACCOUNTS[0].address)

        with pytest.raises(RuntimeError, match="Duplicate signer"):
            collect_assessments(sample_payload(), 3, endpoints, 2.0)


def test_broken_signature_is_rejected():
    def broken(index, payload):
        return {**honest(index, payload), "signature": "zz"}

    with pytest.raises(RuntimeError, match="Invalid signature from node1"):
        collect(broken)


def test_assessment_with_wrong_types_is_rejected():
    def wrong_types(index, payload):
        result = honest(index, payload)
        result["assessment"]["riskScoreBps"] = "high"
        return result

    with pytest.raises(RuntimeError, match="node1 sent an invalid assessment"):
        collect(wrong_types)


@pytest.mark.parametrize("quorum", [0, 5])
def test_quorum_is_checked(quorum):
    with pytest.raises(ValueError):
        collect_assessments(sample_payload(), quorum, [])


def set_endpoints(monkeypatch):
    for index, account in enumerate(ACCOUNTS, start=1):
        monkeypatch.setenv(f"NODE_{index}_URL", f"http://127.0.0.1:810{index}/")
        monkeypatch.setenv(f"NODE_{index}_ADDRESS", account.address)


def test_endpoints_come_from_the_environment(monkeypatch):
    set_endpoints(monkeypatch)

    assert load_endpoints()[1] == NodeEndpoint(
        "node2", "http://127.0.0.1:8102", ACCOUNTS[1].address
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NODE_3_URL", ""),
        ("NODE_3_URL", "file:///etc/passwd"),
        ("NODE_3_ADDRESS", ""),
        ("NODE_3_ADDRESS", ACCOUNTS[0].address.lower()),
    ],
)
def test_bad_endpoints_are_named(monkeypatch, name, value):
    set_endpoints(monkeypatch)
    monkeypatch.setenv(name, value)

    with pytest.raises(RuntimeError, match=name):
        load_endpoints()


def test_aggregator_has_no_access_to_keys():
    assert not hasattr(aggregator, "get_node_key")
    assert not hasattr(aggregator, "process_node")
