"""Create the branch and any pull request of one approved proposal now, with the operator's Git identity."""
import argparse
import json
import os
from pathlib import Path
import sys
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import github_pulls
from service.git_sender import send_one


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=UUID)
    parser.add_argument("proposal", type=UUID)
    args = parser.parse_args()
    if os.getenv("TRACEPILOT_GIT_DESTINATION"):
        os.environ["TRACEPILOT_GIT_DESTINATIONS"] = json.dumps({str(args.workspace): os.environ["TRACEPILOT_GIT_DESTINATION"]})
    if not send_one(args.proposal):
        parser.error("Publication stopped. Check approval, access, versions and operator Git configuration.")
    if str(args.workspace) in github_pulls.targets() and not github_pulls.step(args.proposal):
        print("The branch exists, but the pull request is not open yet. The Git sender tries again.", file=sys.stderr)
    print("refs/heads/tracepilot/" + str(args.proposal))
