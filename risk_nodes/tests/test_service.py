import socket
import threading
import time
from contextlib import contextmanager

import pytest
import requests
import uvicorn
from eth_account import Account

import config
from config import NodeIdentity, get_node_key, load_node_identity
from nodes.aggregator import NodeEndpoint, collect_assessments
from nodes.service import create_app
from tests.test_node import sample_payload


@contextmanager
def running_service(node_id, account):
    listener = socket.create_server(("127.0.0.1", 0))
    app = create_app(NodeIdentity(node_id, account.key.hex()))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()
    while not server.started:
        assert thread.is_alive()
        time.sleep(0.01)

    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_service_signs_with_its_own_key():
    account = Account.create()

    with running_service("node2", account) as url:
        health = requests.get(f"{url}/health", timeout=5).json()
        answer = requests.post(f"{url}/assess", json=sample_payload(), timeout=5)

    assert health == {"status": "healthy", "node_id": "node2", "signer": account.address}
    assert answer.status_code == 200
    assert answer.json()["node_id"] == "node2"
    assert answer.json()["signer"] == account.address


def test_three_services_reach_the_quorum_while_one_is_down():
    accounts = [Account.create() for _ in range(4)]

    with (
        running_service("node1", accounts[0]) as first,
        running_service("node2", accounts[1]) as second,
        running_service("node3", accounts[2]) as third,
    ):
        urls = [first, second, third, "http://127.0.0.1:1"]
        endpoints = [
            NodeEndpoint(f"node{index + 1}", url, accounts[index].address)
            for index, url in enumerate(urls)
        ]
        result = collect_assessments(sample_payload(), 3, endpoints)

    assert result["signers"] == [account.address for account in accounts[:3]]
    assert [error["node_id"] for error in result["node_errors"]] == ["node4"]


@pytest.mark.parametrize(
    ("part", "name", "value"),
    [
        ("features", "amount", 300_000000),
        ("features", "taker_dispute_rate", 2),
        ("features", "unknown", 1),
        ("intent", "taker", "nobody"),
        ("intent", "nonce", 2**64),
        ("intent", "chain_id", 0),
    ],
)
def test_service_refuses_bad_requests(part, name, value):
    payload = sample_payload()
    payload[part][name] = value

    with running_service("node1", Account.create()) as url:
        answer = requests.post(f"{url}/assess", json=payload, timeout=5)

    assert answer.status_code == 422


@pytest.fixture
def clean_environment(monkeypatch):
    for name in ("NODE_ID", "NODE_PRIVATE_KEY", "NODE_1_PRIVATE_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_identity_from_the_environment(monkeypatch, clean_environment):
    monkeypatch.setenv("NODE_ID", "node3")
    monkeypatch.setenv("NODE_PRIVATE_KEY", "0xabc")

    identity = load_node_identity()

    assert identity == NodeIdentity("node3", "0xabc")
    assert "0xabc" not in repr(identity)


def test_node_refuses_keys_of_several_nodes(monkeypatch, clean_environment):
    monkeypatch.setenv("NODE_ID", "node3")
    monkeypatch.setenv("NODE_PRIVATE_KEY", "0xabc")
    monkeypatch.setenv("NODE_1_PRIVATE_KEY", "0xdef")

    with pytest.raises(RuntimeError, match="NODE_1_PRIVATE_KEY") as error:
        load_node_identity()

    assert "0xdef" not in str(error.value)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("NODE_PRIVATE_KEY=0xabc\n", "NODE_ID"),
        ("NODE_ID=node9\nNODE_PRIVATE_KEY=0xabc\n", "NODE_ID"),
        ("NODE_ID=node1\n", "NODE_PRIVATE_KEY is not set"),
    ],
)
def test_incomplete_identity_is_refused(tmp_path, content, message):
    path = tmp_path / ".env.node1"
    path.write_text(content)

    with pytest.raises(RuntimeError, match=message):
        load_node_identity(path)


def test_invalid_key_is_not_repeated_in_the_error():
    with pytest.raises(RuntimeError, match="private key of node1 is not valid") as error:
        create_app(NodeIdentity("node1", "0xsecret"))

    assert "secret" not in str(error.value)


def test_local_key_comes_from_the_file_of_that_node(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RISK_NODES_DIR", tmp_path)
    (tmp_path / ".env.node1").write_text("NODE_ID=node1\nNODE_PRIVATE_KEY=0x11\n")
    (tmp_path / ".env.node2").write_text("NODE_ID=node1\nNODE_PRIVATE_KEY=0x11\n")

    assert get_node_key("node1") == "0x11"
    with pytest.raises(RuntimeError, match="belongs to node1"):
        get_node_key("node2")
    with pytest.raises(RuntimeError, match="not found"):
        get_node_key("node3")
