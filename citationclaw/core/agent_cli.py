"""Shared backwards-compatible CLI flags; no private configuration writes."""
def add_agent_arguments(parser,*,inherit_config=False):
    parser.add_argument('--agent',dest='agent_enabled',action='store_true',default=None if inherit_config else False,help='Enable bounded Stage 4 policy in Phase 4')
    parser.add_argument('--agent-decision-mode',choices=['llm','fixed'],default=None if inherit_config else 'llm')
    parser.add_argument('--agent-online-search',action='store_true',default=None if inherit_config else False,help='Allow bounded supplementary metadata HTTP requests')
    for flag,value in [('source-attempts',4),('tool-budget',16),('model-budget',8),('task-model-budget',40),('max-reading-level',4),('http-request-budget',32),('model-max-tokens',2000)]:
        parser.add_argument('--agent-'+flag,type=int,default=None if inherit_config else value)
    for flag,value in [('time-budget-seconds',120.),('model-timeout-seconds',20.),('http-timeout-seconds',15.)]:
        parser.add_argument('--agent-'+flag,type=float,default=None if inherit_config else value)
    parser.add_argument('--agent-total-api-cost-budget-usd',type=float,default=None,
        help='Conservative stop when exact combined API pricing is unavailable; never an estimated billing guarantee')

def agent_updates(args):
    return {k:v for k,v in vars(args).items() if k.startswith('agent_') and v is not None}
