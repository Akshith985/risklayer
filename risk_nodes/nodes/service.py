"""
One risk node as an HTTP service. It holds one key, its own.

    python -m nodes.service --env-file .env.node1 --port 8101
"""

import argparse

import uvicorn
from eth_account import Account
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from config import NodeIdentity, load_node_identity
from nodes.node import process_node

UINT64_MAX = 2**64 - 1
UINT256_MAX = 2**256 - 1


class IntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chain_id: int = Field(gt=0, le=UINT256_MAX)
    oracle_address: str
    intent_id: int = Field(ge=0, le=UINT256_MAX)
    taker: str
    provider: str
    amount: int = Field(gt=0, le=UINT256_MAX)
    valid_until: int = Field(ge=0, le=UINT64_MAX)
    nonce: int = Field(ge=0, le=UINT64_MAX)


class FeaturesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: int = Field(gt=0, le=UINT256_MAX)
    provider_capacity: int = Field(gt=0, le=UINT256_MAX)
    provider_reversal_rate: float = Field(ge=0, le=1)
    taker_dispute_rate: float = Field(ge=0, le=1)
    account_age_days: int = Field(ge=0)
    transactions_last_hour: int = Field(ge=0)
    payment_method_risk: float = Field(ge=0, le=1)


class AssessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: IntentRequest
    features: FeaturesRequest


def create_app(identity: NodeIdentity | None = None) -> FastAPI:
    """Build the service of one node. Without an identity it is read from the environment."""
    node = identity or load_node_identity()

    try:
        signer = Account.from_key(node.private_key).address
    except Exception:
        # The original error can quote the key.
        raise RuntimeError(f"The private key of {node.node_id} is not valid") from None

    app = FastAPI(title=f"RiskLayer {node.node_id}")

    @app.get("/health")
    def health() -> dict:
        return {"status": "healthy", "node_id": node.node_id, "signer": signer}

    @app.post("/assess")
    def assess(request: AssessRequest) -> dict:
        try:
            return process_node(node.node_id, request.model_dump(), node.private_key)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return app


def main():
    parser = argparse.ArgumentParser(description="RiskLayer risk node service")
    parser.add_argument(
        "--env-file",
        help="file with NODE_ID and NODE_PRIVATE_KEY; the environment is used without it",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8101)
    args = parser.parse_args()

    app = create_app(load_node_identity(args.env_file))
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
