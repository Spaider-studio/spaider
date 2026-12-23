"""Ask two knowledge bases at once, and let one of them read the other.

Knowledge bases are separate: a key of one cannot read the other. A person who may
read both can ask both. For an agent, a steward approves a grant.

    export SPAIDER_API_KEY=sk-...          # a person who is steward of both
    export SPAIDER_AGENT_ID=...            # the first knowledge base, see `spaider agent list`
    export SPAIDER_OTHER_AGENT_ID=...      # the second one
    python 03_swarm_query.py
"""

import os

from spaider import Spaider

QUESTION = "Who manages our largest client, and who do they report to?"


def main() -> None:
    api_key = os.environ["SPAIDER_API_KEY"]
    base_url = os.environ.get("SPAIDER_BASE_URL", "http://localhost:8000")
    hr_id, sales_id = os.environ["SPAIDER_AGENT_ID"], os.environ["SPAIDER_OTHER_AGENT_ID"]

    with (
        Spaider(api_key=api_key, agent_id=hr_id, base_url=base_url) as hr,
        Spaider(api_key=api_key, agent_id=sales_id, base_url=base_url) as sales,
    ):
        hr.ingest("Carol Reed reports to the VP of Operations.", wait=True)
        sales.ingest("Acme Corp is our largest client. Its account manager is Carol Reed.", wait=True)

        result = hr.swarm_query(QUESTION, target_agents=[hr_id, sales_id])
        print(f"Question: {QUESTION}")
        print(f"Answer:   {result.answer}")
        print(f"Asked:    {', '.join(result.agents_involved)}")

        # From now on the agents of HR find what Sales knows, until someone revokes it.
        grant = hr.request_grant(sales_id)
        sales.approve_grant(grant["id"])
        for item in hr.recall("largest client", federated=True)["results"]:
            print(f"  - {item['text']}")
        sales.revoke_grant(grant["id"])


if __name__ == "__main__":
    main()
