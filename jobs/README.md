# Control Tower jobs

Two Cloud Run jobs that Control Tower owns. Control Tower starts each one with
`jobs.run` and one env override, `RELEASE_ID`. Each job signs in to the machine
API with its own service account (Google ID token, audience = the API URL) and
calls only the endpoints of its allow-list key. The deploy pipeline cannot post
eval or sanity results, and the deploy token never reaches these jobs.

Both run in `athena-vpc` (VPC connector, egress all-traffic) because they need
the internal LiteLLM service.

| Job | Folder | Starts when | Calls (key) |
| --- | --- | --- | --- |
| `ct-eval-runner` | `eval_runner/` | A deploy report succeeded (staging or production) | `POST /releases/{id}/eval-runs`, `POST /eval-runs/{id}/result` (`evals`) |
| `ct-sanity` | `sanity/` | A production eval passed | `POST /releases/{id}/sanity-runs`, `POST /releases/{id}/sanity-results` (`sanity`) |

## ct-eval-runner

1. Gets the run from Control Tower: target URL, expected revision, cases URI + sha256, results prefix, judge model.
2. Downloads `cases.yaml` (GCS JSON API) and checks the sha256.
3. Calls `GET <target>/health` and checks `revision`.
4. Sends each case to `POST <target>/v1/chat` with an ID token for the target URL, runs the fixed checks, then the judge (LiteLLM `/v1/chat/completions`, JSON score 1-5).
5. Writes the transcript to `<results_prefix>/<eval_run_id>.json` and posts the result.

Outcomes per case: `pass`; `fail` (wrong answer, agent HTTP error, timeout); `error` (judge failure). A wrong revision or a changed cases file makes the whole run `status: error`. Control Tower computes the pass rate and decides.

| Env | Value |
| --- | --- |
| `RELEASE_ID` | Set by Control Tower per run |
| `CT_API_URL` | Control Tower machine API URL |
| `LITELLM_BASE_URL` | Internal LiteLLM URL |
| `LITELLM_JUDGE_KEY` | From secret `litellm-key-ct-eval-judge` |

Service account `ct-eval`:
- `roles/run.invoker` on the agent services (staging and production)
- `roles/storage.objectViewer` on the eval cases bucket
- `roles/storage.objectCreator` on the eval results bucket
- `roles/secretmanager.secretAccessor` on `litellm-key-ct-eval-judge`

## ct-sanity

1. Gets the context from Control Tower: agent account, key alias, eval window, expected `ct.*` attributes, settings.
2. Runs four checks, then posts all results. The doc's other checks (`vpcsc_perimeter`, `cmek`, `psc_routing`, `residency`) are posted as `skipped`.

| Check | API | Passes when |
| --- | --- | --- |
| `no_direct_model_access` | Policy Troubleshooter v3 `iam:troubleshoot` | every permission in `vertex_permissions` is `CANNOT_ACCESS` for the agent account (an `UNKNOWN_*` answer fails) |
| `gateway_routing` | LiteLLM `/key/list` + `/spend/logs` | the agent's key has at least `min_calls` calls in the eval window |
| `guardrails` | Model Armor template GET + LiteLLM `/guardrails/list` | the jailbreak filter is `ENABLED`, RAI filters exist, and LiteLLM has a default-on `model_armor` guardrail for pre_call and post_call |
| `traces` | Cloud Trace v1 `traces.list` | at least one trace has `ct.release_id` and `ct.agent_identifier` (polls every 15 s up to `trace_wait_seconds`) |

| Env | Value |
| --- | --- |
| `RELEASE_ID` | Set by Control Tower per run |
| `CT_API_URL` | Control Tower machine API URL |
| `LITELLM_BASE_URL` | Internal LiteLLM URL |
| `LITELLM_VIEWER_KEY` | From secret `litellm-ct-viewer-key` (LiteLLM role `proxy_admin_viewer`) |

Service account `ct-sanity`:
- `roles/iam.securityReviewer` (Policy Troubleshooter reads IAM policies)
- `roles/modelarmor.viewer`
- `roles/cloudtrace.user`
- `roles/secretmanager.secretAccessor` on `litellm-ct-viewer-key`

## How Control Tower starts them

The Control Tower runtime account has `roles/run.jobsExecutorWithOverrides` on
these two jobs only. After a deploy report, Control Tower runs `ct-eval-runner`;
after a production eval passes, it runs `ct-sanity`. Each run overrides only
`RELEASE_ID`.

## Local checks

```bash
cd jobs/eval_runner && uv run --group dev pytest && uv run --group dev ruff check .
cd jobs/sanity      && uv run --group dev pytest && uv run --group dev ruff check .
```

For a local run against a local Control Tower (`CT_DEV_AUTH=true`), set
`CT_DEV_MACHINE=<allow-listed account>`: the jobs then send `X-CT-Dev-Machine`
in place of an ID token.

## Verify in the cloud

- Policy Troubleshooter v3 request shape (`principal` = account email) and its answers without organization access.
- LiteLLM 1.108.4: `/key/list?key_alias=` exact match, `/spend/logs` filters and the `startTime` format, `/guardrails/list` showing `default_on` and `mode`.
- Model Armor endpoint and template fields in asia-southeast1.
- Cloud Trace v1 filter syntax for dotted label keys (`+ct.release_id:<id>`), and how long spans take to arrive.
- ID token with the tagged revision URL as audience.
