# MQ + ACE rollout guide

## First switch

Use Python 3.14 and the existing per-service environments. The previous launcher created visible processes and an unauthenticated list of process IDs. Close those legacy service windows during a planned restart before switching. The new launcher deliberately leaves unverified processes alone. No credentials need to be copied into the commands.

From the repository root on Windows, run these commands separately.

~~~powershell
.\scripts\start-all.cmd -CheckOnly
.\scripts\start-all.cmd
.\scripts\stop-all.cmd
~~~

On Linux use bash scripts/start-all.sh --check-only, bash scripts/start-all.sh and bash scripts/stop-all.sh. Use -Setup or --setup to install from the component locks in a fresh deployment. Select the existing provider. Setup can write provider preferences, so preserve local configuration before using it. Normal start does not edit configuration.

| Component | Default port | Health |
|---|---:|---|
| MCP | 8010 | /healthz |
| Agent | 8002 | /api/health |
| Streamlit | 8003 | /_stcore/health |
| Existing dashboard | 8004 | /healthz |
| Dashboard V2 | 8005 | /healthz |

Both dashboards serve /dashboard. Use HTTPS if MCP has its certificate and key configured. V2 binds to loopback and uses the dashboard Python environment and original log parser. Change DASHBOARD_V2_PORT in dashboard_v2/.env to override its port. V1 stays active indefinitely. Use -SkipDashboardV2 or -SkipDashboardV1 for individual launches and -SkipDashboard for both. Shell equivalents are --skip-dashboard-v2, --skip-dashboard-v1 and --skip-dashboard. Skips do not stop existing workers.

## Startup and shutdown

Check the terminal summary and logs/startup/launcher.log. Each service also has a rotating log in that directory with a 5 MB limit and three backups. Keep logs private. Readiness checks allow 45 seconds per service and require MCP tools on the agent. Model authentication is checked separately. A failed service returns a nonzero exit status without stopping healthy ones. Correct the issue and repeat start. A worker that timed out can still finish initializing.

Stop sends an authenticated loopback request to each managed worker in reverse order. Each worker interrupts its own main thread and exits forcibly after eight seconds if needed. Failed shutdown records remain in scripts/.services for investigation. Protect this directory and never share its contents. A conflict with another process needs separate investigation. Do not kill a process by port alone.

## Model and MCP

OPENAI_MODEL selects the model. GPT-6.2 Astra and Sol use Responses with streaming, encrypted reasoning for stateless follow-ups, and no temperature. OPENAI_REASONING_EFFORT defaults to medium. Existing provider settings apply to other models. Use the agent environment to run scripts/check_model.py for a billable synthetic two-turn check. This sends no production tool data.

The agent uses LangChain create_agent and the checkpointer's public thread deletion method. Transport timeouts remain 30 seconds for normal operations and 300 seconds for streaming reads. The Python 3.14 locks include separate Claude and Gemini variants. Recompile with uv pip compile --python-version 3.14 --universal for each component after changing its requirements. Resolve optional adapters against the agent base lock.

## Dashboard acceptance

Compare the same retained MCP query files on both dashboards with V2 set to All logs. Compare tool counts, errors and mean duration. A single question can make several tool calls. First text and completion are measured at the Streamlit client from dispatch until receipt, excluding browser rendering. Expand a question for model calls and matching server tool timings. Parallel durations can overlap. No question timings are inferred for older logs.

V2 uses logs/events.sqlite for timestamps, random question and request identifiers, stage, duration and outcome. Chat text and tool arguments are excluded. Treat this database as operational data. It grows until archived. Stop the stack before archiving it. Missing or locked telemetry can leave incomplete timelines. The legacy query log remains authoritative. Remote servers without the correlation hook do not provide linked timings.

## Tests and rollback

Run the following from the repository root in an isolated Python 3.14 environment.

~~~text
python -m pip install pytest==9.2.0 -r mqacemcpserver/requirements.lock -r agent/requirements.lock
python -m pytest -q mqacemcpserver/tests scripts/test_modernization.py
python scripts/check_stack.py
~~~

The stack check also requires the four application environments, TLS/auth settings, query logging and the certificate lookup tool. It uses ports 18002–18005 and 18010. Set CHECK_TRANSPORT=sse to exercise legacy SSE. It uses temporary logs and state and stops test workers afterwards.

For rollback stop the new workers first. For a model-only rollback restore the previous OPENAI_MODEL and restart. To roll back V2 alone restart with -SkipDashboardV2. For a complete rollback redeploy the previous release and its saved environments, preserving existing configuration, resources and logs. Keep V1 running until its owner explicitly approves retirement.
