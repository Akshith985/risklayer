import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

RISK_NODES_DIR = Path(__file__).resolve().parent
NODE_IDS = ["node1", "node2", "node3", "node4"]


@dataclass(frozen=True)
class NodeIdentity:
    node_id: str
    private_key: str = field(repr=False)


def node_env_file(node_id: str) -> Path:
    """The file that holds the key of one node, such as .env.node1."""
    return RISK_NODES_DIR / f".env.{node_id}"


def load_node_identity(env_file: str | Path | None = None) -> NodeIdentity:
    """
    Read the ID and key of one node, from a file or from the environment.

    Keys of several nodes in one place would undo the quorum, so that is refused.
    """
    if env_file is None:
        source, values = "the environment", dict(os.environ)
    else:
        if not Path(env_file).is_file():
            raise RuntimeError(f"Node environment file not found: {env_file}")
        source, values = str(env_file), dotenv_values(env_file)

    shared = sorted(
        name
        for name, value in values.items()
        if value and re.fullmatch(r"NODE_\d+_PRIVATE_KEY", name)
    )
    if shared:
        raise RuntimeError(
            f"{source} holds keys of several nodes ({', '.join(shared)}). "
            "A node may only have its own key, in NODE_PRIVATE_KEY"
        )

    node_id = (values.get("NODE_ID") or "").strip()
    private_key = (values.get("NODE_PRIVATE_KEY") or "").strip()

    if node_id not in NODE_IDS:
        raise RuntimeError(f"NODE_ID in {source} must be one of {', '.join(NODE_IDS)}")
    if not private_key:
        raise RuntimeError(f"NODE_PRIVATE_KEY is not set in {source}")

    return NodeIdentity(node_id=node_id, private_key=private_key)


def get_node_key(node_id: str) -> str:
    """Key of a local node, from its own file."""
    identity = load_node_identity(node_env_file(node_id))

    if identity.node_id != node_id:
        raise RuntimeError(f"{node_env_file(node_id)} belongs to {identity.node_id}")

    return identity.private_key
