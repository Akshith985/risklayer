import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

import requests
from dotenv import load_dotenv
from web3 import Web3

from nodes.signer import hash_assessment, recover_signer


NODE_COUNT = 4
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_RESPONSE_BYTES = 64 * 1024

# Assessment fields that a node only repeats, and where they come from in the intent.
INTENT_FIELDS = {
    "intentId": "intent_id",
    "taker": "taker",
    "provider": "provider",
    "amount": "amount",
    "validUntil": "valid_until",
    "nonce": "nonce",
}


class NodeRequestError(Exception):
    """A node gave no usable answer. The message is safe to show to API users."""


@dataclass(frozen=True)
class NodeEndpoint:
    node_id: str
    url: str
    signer: str


def load_endpoints() -> list[NodeEndpoint]:
    """Read NODE_1_URL and NODE_1_ADDRESS to NODE_4_URL and NODE_4_ADDRESS from the environment."""
    endpoints: list[NodeEndpoint] = []

    for index in range(1, NODE_COUNT + 1):
        url = os.getenv(f"NODE_{index}_URL", "").strip().rstrip("/")
        signer = os.getenv(f"NODE_{index}_ADDRESS", "").strip()

        if not url.startswith(("http://", "https://")):
            raise RuntimeError(f"NODE_{index}_URL must be set to an http(s) URL")
        if not Web3.is_address(signer):
            raise RuntimeError(f"NODE_{index}_ADDRESS must be set to the address of the node")
        if any(signer.lower() == other.signer.lower() for other in endpoints):
            raise RuntimeError(f"NODE_{index}_ADDRESS is used by another node")

        endpoints.append(NodeEndpoint(f"node{index}", url, signer))

    return endpoints


def request_assessment(endpoint: NodeEndpoint, payload: dict, timeout: float) -> dict:
    """Ask one node for its signed assessment and check the shape of the answer."""
    deadline = time.monotonic() + timeout
    body = b""

    try:
        with requests.post(
            f"{endpoint.url}/assess",
            json=payload,
            timeout=timeout,
            stream=True,
            allow_redirects=False,
        ) as response:
            for chunk in response.iter_content(1024):
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise NodeRequestError("response is too large")
                if time.monotonic() > deadline:
                    raise NodeRequestError("timed out")
            status = response.status_code
    except requests.Timeout:
        raise NodeRequestError("timed out") from None
    except requests.RequestException:
        raise NodeRequestError("unreachable") from None

    if status != 200:
        raise NodeRequestError(f"answered with HTTP {status}")

    try:
        result = json.loads(body)
    except (ValueError, RecursionError):
        raise NodeRequestError("sent no valid JSON") from None

    if (
        not isinstance(result, dict)
        or not isinstance(result.get("assessment"), dict)
        or not all(
            isinstance(result.get(name), str)
            for name in ("signer", "signature", "message_hash")
        )
        or not isinstance(result.get("risk_reasons"), list)
        or not all(isinstance(reason, str) for reason in result["risk_reasons"])
    ):
        raise NodeRequestError("sent an incomplete assessment")

    # The name comes from our own configuration, not from the answer.
    return {**result, "node_id": endpoint.node_id}


def request_all(
    endpoints: list[NodeEndpoint], payload: dict, timeout: float
) -> tuple[list[dict], list[dict]]:
    """Ask all nodes at the same time. Returns the answers and the errors, in the order of the nodes."""
    executor = ThreadPoolExecutor(max_workers=len(endpoints))
    futures = [
        executor.submit(request_assessment, endpoint, payload, timeout)
        for endpoint in endpoints
    ]
    # A node that sends its answer very slowly must not hold up the others.
    wait(futures, timeout=timeout + 1)
    executor.shutdown(wait=False, cancel_futures=True)

    results = []
    errors = []

    for endpoint, future in zip(endpoints, futures):
        try:
            if not future.done():
                raise NodeRequestError("timed out")
            results.append(future.result())
        except NodeRequestError as exc:
            errors.append({"node_id": endpoint.node_id, "error": str(exc)})

    return results, errors


def matches_intent(assessment: dict, intent: dict) -> bool:
    """True when the assessment is about the intent that the nodes were asked for."""
    return all(
        str(assessment.get(field)).lower() == str(intent[name]).lower()
        for field, name in INTENT_FIELDS.items()
    )


def collect_assessments(
    payload: dict,
    quorum: int = 3,
    endpoints: list[NodeEndpoint] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict:
    """
    Collect signed assessments from the node services and verify them.

    A node that gives no usable answer is listed in node_errors. A node that
    signs something else, or with another key, fails the whole request.
    """
    if quorum < 1 or quorum > NODE_COUNT:
        raise ValueError(f"Quorum must be between 1 and {NODE_COUNT}")

    if endpoints is None:
        endpoints = load_endpoints()

    intent = payload["intent"]
    chain_id = int(intent["chain_id"])
    oracle_address = intent["oracle_address"]
    expected_signers = {
        endpoint.node_id: endpoint.signer.lower() for endpoint in endpoints
    }

    results, errors = request_all(endpoints, payload, timeout)

    if len(results) < quorum:
        error_details = "; ".join(
            f"{item['node_id']}: {item['error']}"
            for item in errors
        )

        raise RuntimeError(
            f"Quorum not reached: {len(results)}/{quorum} signatures. "
            f"Node errors: {error_details}"
        )

    reference_assessment = results[0]["assessment"]

    if not matches_intent(reference_assessment, intent):
        raise RuntimeError(
            f"{results[0]['node_id']} assessed a different intent"
        )

    # Computed here, because a node could send any hash.
    try:
        reference_hash = hash_assessment(
            chain_id,
            oracle_address,
            reference_assessment,
        )
    except Exception:
        raise RuntimeError(
            f"{results[0]['node_id']} sent an invalid assessment"
        ) from None

    unique_signers = set()
    valid_results = []

    for result in results:
        if result["assessment"] != reference_assessment:
            raise RuntimeError(
                f"{result['node_id']} produced a different assessment"
            )

        if result["message_hash"].lower().removeprefix("0x") != reference_hash:
            raise RuntimeError(
                f"{result['node_id']} signed a different digest"
            )

        try:
            recovered = recover_signer(
                chain_id,
                oracle_address,
                result["assessment"],
                result["signature"],
            )
        except Exception:
            raise RuntimeError(
                f"Invalid signature from {result['node_id']}"
            ) from None

        signer = recovered.lower()

        # Any valid key could sign, so it has to be the key of this node.
        if signer != expected_signers[result["node_id"]]:
            raise RuntimeError(
                f"Invalid signature from {result['node_id']}: "
                f"signed by {recovered}"
            )

        if signer in unique_signers:
            raise RuntimeError(
                f"Duplicate signer detected: {recovered}"
            )

        unique_signers.add(signer)
        valid_results.append({**result, "signer": recovered})

    if len(valid_results) < quorum:
        raise RuntimeError("Insufficient valid signatures")

    return {
        "assessment": reference_assessment,
        "digest": reference_hash,
        "message_hash": reference_hash,
        "signatures": [
            result["signature"] for result in valid_results
        ],
        "signers": [
            result["signer"] for result in valid_results
        ],
        "node_results": [
            {
                "node_id": result["node_id"],
                "signer": result["signer"],
                "risk_reasons": result["risk_reasons"],
            }
            for result in valid_results
        ],
        "quorum": quorum,
        "collected": len(valid_results),
        "node_errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(
        description="RiskLayer 3-of-4 signature aggregator"
    )

    parser.add_argument(
        "--input",
        default="data/node_input.json",
    )

    parser.add_argument(
        "--quorum",
        type=int,
        default=3,
    )

    parser.add_argument(
        "--output",
        default="data/aggregated_assessment.json",
    )

    parser.add_argument(
        "--env-file",
        default="../backend/.env",
        help="file with the URL and address of each node",
    )

    args = parser.parse_args()
    load_dotenv(args.env_file)

    input_path = Path(args.input)
    output_path = Path(args.output)

    with input_path.open("r", encoding="utf-8") as file:
        payload = json.load(file)

    result = collect_assessments(
        payload=payload,
        quorum=args.quorum,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as file:
        json.dump(result, file, indent=4)

    print("\n========== RISKLAYER AGGREGATOR ==========")
    print("Assessment digest:", result["digest"])
    print("Collected signatures:", result["collected"])
    print("Required quorum:", result["quorum"])

    for signer in result["signers"]:
        print("Verified signer:", signer)

    print("Approved:", result["assessment"]["approved"])
    print("Risk score:", result["assessment"]["riskScoreBps"])
    print("Output:", output_path)
    print("\nSUCCESS: Signature quorum reached.")


if __name__ == "__main__":
    main()



