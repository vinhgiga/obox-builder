from obox import policy

from .models import Execution
from .rules import APPROVED


@policy(Execution)
class ExecutionPolicy:
    lock_when = APPROVED

    def scope(self, ctx):
        if not ctx.has_perm("checksheet.execution.all"):
            return {"created_by_id": ctx.user.id}
        return None
