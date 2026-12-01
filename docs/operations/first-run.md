# Register an agent and submit a run

**Fastest path:** run `python scripts/demo.py` after starting the stack. It creates a tenant, an admin token, tools, sample agents and runs, and prints the credentials for the dashboard. `python scripts/demo.py token` issues a new token later. The rest of this page does the same steps by hand.

From the repository root, start the local stack and build the operator image. The operator is a Compose profile for administrative tasks. It provisions a tenant membership and issues short-lived local development tokens. The API receives only the public verification key. The examples use PowerShell. Bash equivalents follow in [Bash and zsh](#bash-and-zsh).

```powershell
docker compose up --build -d --wait
docker compose build operator
$tenantId = (docker compose run --rm --no-deps -T operator grant --tenant workshop --subject developer-one --role developer).Trim()
$accessToken = (docker compose run --rm --no-deps -T operator token --subject developer-one).Trim()
$headers = @{ Authorization = "Bearer $accessToken" }
$rootUrl = "http://127.0.0.1:8080/v1/tenants/$tenantId"
```

Open the [dashboard](http://127.0.0.1:8080) and enter the tenant ID and access token. Under **Agents**, choose **Create agent**. Saving it opens the first version with a setup checklist. Pick a provider:

- **Mock model** runs locally with no model server. It answers with the input, or calls a granted tool when the input asks for one.
- **Real model** sends requests to an Ollama or OpenAI-compatible server. The model field suggests names that healthy workers serve and warns when none does, because those runs would wait in the queue. [Connect a model](model-runtime.md)
- **Built-in receipt** skips the model and returns a hash of the input.

Grant tools under **Tool permissions**. The model sees only granted tools and decides which one each step needs. Administrators install tools from the **Tools** page. Save the draft, publish it, then select **Start run**. The **Try** buttons fill in an input that exercises each granted tool. The run page shows the answer, or explains a failure code in plain language, and tails the execution timeline.

The dashboard keeps the token in page memory, so reloading or disconnecting clears it. Tick **Keep me connected in this browser tab** to survive reloads. The token then stays in that tab's session storage until you disconnect or close the tab. A banner warns five minutes before the token expires. Settings saves the theme preference on this device.

For the equivalent API workflow, create an agent once. On subsequent visits, retrieve its ID with `GET /agents`. The same agent can have multiple published versions.

```powershell
$agent = Invoke-RestMethod -Method Post -Uri "$rootUrl/agents" -Headers $headers -ContentType application/json -Body '{"name":"Reporter"}'
$config = @{
  instructions = "Return a receipt for the submitted input."
  provider = "builtin"
  model = "receipt"
  limits = @{ max_steps = 5; max_tokens = 2048; timeout_seconds = 3600 }
  tool_version_ids = @()
} | ConvertTo-Json -Depth 4
$versionsUrl = "$rootUrl/agents/$($agent.id)/versions"
$version = Invoke-RestMethod -Method Post -Uri $versionsUrl -Headers $headers -ContentType application/json -Body $config
Invoke-RestMethod -Method Post -Uri "$versionsUrl/$($version.id)/publish" -Headers $headers
```

Submit to the published version. Keep the same key and body to retry an individual submission. Use a fresh key for a new task.

```powershell
$submissionHeaders = $headers.Clone()
$submissionHeaders["Idempotency-Key"] = [guid]::NewGuid().ToString()
$body = @{ agent_version_id = $version.id; input = @{ text = "A worker recovered its checkpoint." } } | ConvertTo-Json
$run = Invoke-RestMethod -Method Post -Uri "$rootUrl/runs" -Headers $submissionHeaders -ContentType application/json -Body $body
Invoke-RestMethod -Uri "$rootUrl/runs/$($run.id)" -Headers $headers
Invoke-RestMethod -Uri "$rootUrl/runs/$($run.id)/events" -Headers $headers
Invoke-RestMethod -Uri "$rootUrl/runs/$($run.id)/attempts" -Headers $headers
Invoke-RestMethod -Uri "$rootUrl/workers" -Headers $headers
```

A successful submission returns 201 and the queued run. An identical retry returns 200 and the same ID, including after version deactivation. Changing the input under the same key returns 409. The timeline begins with CREATED and QUEUED. To cancel queued work, post to `/runs/{id}/cancel`; both cancellation transitions appear in history.

Poll the run until it reaches SUCCEEDED. A receipt worker computes SHA-256 over the UTF-8 JSON input with sorted keys, compact separators and unescaped Unicode. The result identifies the worker and attempt. This built-in handler uses no model credentials and accepts no tool grants.

## Bash and zsh

The same walkthrough with `curl`. `python3` extracts fields from the JSON responses, so no extra tools are needed.

```sh
docker compose up --build -d --wait
docker compose build operator
tenant_id=$(docker compose run --rm --no-deps -T operator grant --tenant workshop --subject developer-one --role developer | tr -d '\r')
token=$(docker compose run --rm --no-deps -T operator token --subject developer-one | tr -d '\r')
root="http://127.0.0.1:8080/v1/tenants/$tenant_id"
api() { curl -fsS -H "Authorization: Bearer $token" -H "Content-Type: application/json" "$@"; }
field() { python3 -c "import json,sys; print(json.load(sys.stdin)['$1'])"; }

agent_id=$(api -X POST "$root/agents" -d '{"name":"Reporter"}' | field id)
version_id=$(api -X POST "$root/agents/$agent_id/versions" -d '{"instructions":"Return a receipt for the submitted input.",
  "provider":"builtin","model":"receipt","tool_version_ids":[],
  "limits":{"max_steps":5,"max_tokens":2048,"timeout_seconds":3600}}' | field id)
api -X POST "$root/agents/$agent_id/versions/$version_id/publish" > /dev/null

run_id=$(api -X POST "$root/runs" -H "Idempotency-Key: $(python3 -c 'import uuid; print(uuid.uuid4())')" \
  -d "{\"agent_version_id\":\"$version_id\",\"input\":{\"text\":\"A worker recovered its checkpoint.\"}}" | field id)
api "$root/runs/$run_id"
api "$root/runs/$run_id/events"
```

Use `curl -N -H "Accept: text/event-stream" ...` on `/runs/{id}/events` to tail the live stream instead.

## Tenant identity and storage

The local issuer uses RS256 and a default token lifetime of 30 minutes. To issue eight-hour tokens locally, set `AGENTOS_LOCAL_TOKEN_MINUTES=480` in the repository root's `.env` and run `python scripts/demo.py token`. The setting applies to newly issued tokens. The first token command generates a key pair in persistent Compose volumes. Only the operator mounts the private key. Membership is looked up on every request using the verified issuer, subject and requested tenant. The tenant API role is a non-owner subject to forced PostgreSQL row-level security. Tenant-qualified foreign keys also apply to privileged writers.

Use `operator grant` again to change a membership role. Viewers and approvers have read access to the Phase 2 API. Developers and admins can manage versions and submit or cancel runs. For an external RS256 issuer, provision its subject with `grant --issuer <issuer>`, configure `AGENTOS_TOKEN_ISSUER` and `AGENTOS_TOKEN_AUDIENCE`, and mount its trusted public PEM at the API's `AGENTOS_TOKEN_PUBLIC_KEY_FILE` (default `/keys/public/issuer.pem`). Obtain access tokens from that issuer. External key distribution and rotation are operator-managed.

The default tenant limits are 1,000 outstanding runs, 120 fresh submissions per minute and four concurrent claims. PostgreSQL serializes quota checks per tenant. Redis enforces the submission rate window. Each enqueue writes a run event and an outbox row in one transaction. The publisher sends a wakeup, and the next worker with capacity claims an eligible run. [Worker operations](worker-failure-runbook.md)
