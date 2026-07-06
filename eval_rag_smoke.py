"""RAG smoke evaluator -- 3 pre-shipped questions, binary PASS/FAIL per question.

The Lab smoke evaluator proves the grounding-check logic that the Integration's
RAG grounding-rate harness scales up. It is binary by design (PASS/FAIL per
question, exit 0 iff all PASS); it does not aggregate a rate, and it does NOT
apply decline-exclusion -- the three smoke questions are all answerable
against the seeded fixtures, so a decline at the Lab tier is a defect.

Grounding-check methodology (Lab smoke):

  A response is grounded iff (a) response.citations has length >= 1 AND
  (b) every chunk_id in response.citations is present in the candidate set
  returned by the retrieval call for the same question. The Lab smoke does
  NOT apply decline-exclusion (the Lab's 3 questions are all answerable
  against the seeded Weaviate; decline is not in scope at the Lab tier).

The same paragraph appears in the published Applied Lab page so the
documented methodology and the code that scores against it stay in sync.
"""

import json
import os
import sys

import httpx

API_URL = os.environ.get("API_URL", "http://localhost:8000")


def score_grounding(response: dict, candidate_ids: set) -> bool:
    """Return True iff `response` is grounded per the Lab smoke methodology.

    `response` is the JSON body returned by POST /rag/answer.
    `candidate_ids` is the set of chunk_ids returned for the same question.
    """
    citations = response.get("citations", [])
    # (a) at least one citation
    if len(citations) < 1:
        return False
    # (b) every cited chunk_id is in the candidate set
    for citation in citations:
        if citation["chunk_id"] not in candidate_ids:
            return False
    return True


def evaluate_question(question: dict) -> bool:
    """Issue one POST /rag/answer; return True iff the response is grounded."""
    payload = {
        "question": question["question"],
        "k": question.get("k", 4),
    }
    response = httpx.post(
        f"{API_URL}/rag/answer",
        json=payload,
        timeout=60.0,
    )
    response.raise_for_status()
    body = response.json()

    # Read candidate set from the `retrieved` field on the response body
    candidate_ids = {chunk["chunk_id"] for chunk in body.get("retrieved", [])}

    return score_grounding(body, candidate_ids)


def main() -> int:
    """Iterate the three smoke questions, print PASS/FAIL, return 0 iff all PASS."""
    fixture_path = os.path.join(os.path.dirname(__file__), "data", "rag_smoke.json")
    with open(fixture_path) as fh:
        questions = json.load(fh)

    all_pass = True
    for q in questions:
        try:
            grounded = evaluate_question(q)
        except Exception as exc:
            print(f"FAIL  {q['question_id']}: error — {exc}")
            all_pass = False
            continue

        status = "PASS" if grounded else "FAIL"
        print(f"{status}  {q['question_id']}: {q['question']}")
        if not grounded:
            all_pass = False

    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())