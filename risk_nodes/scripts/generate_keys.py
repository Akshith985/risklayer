import os
import sys
from pathlib import Path

from eth_account import Account

# Add risk_nodes to Python's module search path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import NODE_IDS, node_env_file

FIRST_PORT = 8101


def main():
    for node_id in NODE_IDS:
        if node_env_file(node_id).exists():
            raise RuntimeError(
                f"{node_env_file(node_id)} already exists. Refusing to overwrite keys."
            )

    settings = []

    for index, node_id in enumerate(NODE_IDS):
        account = Account.create()

        # Only the owner may read the file, from the start.
        descriptor = os.open(
            node_env_file(node_id), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(f"NODE_ID={node_id}\nNODE_PRIVATE_KEY=0x{account.key.hex()}\n")

        settings.append(f"NODE_{index + 1}_URL=http://127.0.0.1:{FIRST_PORT + index}")
        settings.append(f"NODE_{index + 1}_ADDRESS={account.address}")

    print("Generated four local node identities, one file each:\n")
    for node_id in NODE_IDS:
        print(node_env_file(node_id))

    print("\nDo not share or publish these files.")
    print("\nAdd these lines to backend/.env. They hold no secrets:\n")
    print("\n".join(settings))


if __name__ == "__main__":
    main()
