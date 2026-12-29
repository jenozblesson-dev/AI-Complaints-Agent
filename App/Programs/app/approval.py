"""Who must approve an outcome. Fixed rules only. Nobody can pick the approver by hand."""
from decimal import Decimal

from app.dates import RULES

TEAM_LEADER, MANAGER, HEAD_OF_SERVICE, HEAD_OF_COMPLIANCE = "teamleader", "complaints", "headservice", "headcompliance"
# A more senior approver steps in for these two. For the two Heads the case waits
COVER = {TEAM_LEADER: HEAD_OF_SERVICE, MANAGER: HEAD_OF_SERVICE}
ANOTHER_NEEDED = ("Another approver is needed, because this complaint is about the work of the person who would approve it. No company "
                  "document says who that is, so the app does not choose.")
AWAY = "The person who must approve this is away, and nobody more senior can step in. The case waits."


def by_amount(total):
    """The approvers for a total: money lost, interest, and the payment for upset and trouble."""
    total = Decimal(str(total))
    if total < 0:
        raise ValueError("A total cannot be below zero")
    if total == 0:
        return [MANAGER]
    if total <= RULES["team_leader_approves_up_to"]:
        return [TEAM_LEADER]
    if total <= RULES["head_of_service_approves_up_to"]:
        return [HEAD_OF_SERVICE]
    return [HEAD_OF_SERVICE, HEAD_OF_COMPLIANCE]


def approvers(total, handler="", involved=(), away=()):
    """Gives (who must approve, problem). With a problem, nobody can approve yet and the Complaints Manager is told."""
    found = []
    for name in by_amount(total):
        if name in away:
            name = COVER.get(name)
            if not name or name in away:
                return [], AWAY
        if name == handler or name in involved:
            return [], ANOTHER_NEEDED
        found.append(name)
    return found, ""
