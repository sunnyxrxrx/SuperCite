"""Run-local metering for shared HTTP clients; token limits checked between responses."""

from contextvars import ContextVar
from citationclaw.app.token_meter import METER

active = ContextVar("investigation_budget", default=None)


class Budget:
    def __init__(self, prior=None, requests=0):
        self.prior = prior
        self.requests = requests
        self.task = None

    def exhausted(self):
        if self.task:
            if self.task.request_limit and self.requests >= self.task.request_limit:
                return "request_limit"
            if (
                self.task.token_limit
                and METER.summary(self.prior)["totals"]["total_tokens"] >= self.task.token_limit
            ):
                return "token_limit"
        return None


async def before_http(request):
    budget = active.get()
    if budget:
        if budget.exhausted():
            raise RuntimeError("调查调用预算已用尽")
        budget.requests += 1
