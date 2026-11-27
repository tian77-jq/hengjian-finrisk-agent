# DeepSeek official Search / Fetch integration

This is a separate, explicit N2/T1 source-discovery tool. It does not alter the
ongoing explanation-generation and review/export implementation. Existing
Chat Completions requests are unchanged; Flash is not falsely advertised as
executing the Responses API's server-side `web_search` tool.

Official contracts checked on 2026-11-11:

- https://api-docs.deepseek.com/zh-cn/guides/search/
- https://api-docs.deepseek.com/api/search/
- https://api-docs.deepseek.com/api/fetch/
- https://api-docs.deepseek.com/zh-cn/guides/responses_api/

The backend calls `https://api.deepseek.com/v1/tools/search` and
`https://api.deepseek.com/v1/tools/fetch`. It uses the existing approved
`FinancialAgent/DeepSeek` Windows credential target by default. No key is
returned to the page, passed in argv or stored in receipts. The optional env
credential source is explicit, with no fallback to TokenHub or Jev.

## Product entry

The main workbench links to `/web-search`. Search and candidate-page Fetch are
explicit actions, protected by the existing loopback Host, Origin, JSON and
session-token guards. Opening the page, inspecting status or reading history
does not perform search, fetch or model generation.

PowerShell (the script is ASCII, so Windows PowerShell encoding does not break
Chinese string delimiters):

```powershell
& .\tools\start_websearch_workbench.ps1 -EnableWebSearch
```

An isolated worktree without a venv can pass `-Python` pointing to an existing
project Python. The script uses a separate default database in
`var/websearch/workbench.db`; all generation roles stay off. It restores its
process environment on exit. It does not edit user/global environment values.

The standard `tools/start_model_workbench.ps1` launcher enables search readiness
by default along with the existing model workbench. No additional environment
command or separate search restart is needed. Search/Fetch still run only on an
explicit user action; page loads and history reads issue no provider requests.
Pass `-DisableWebSearch` to that launcher to explicitly disable this tool.

For a raw `finrisk.cli serve` process, explicitly set
`FINRISK_WEBSEARCH_ENABLED=1` in its launch environment. The backend default
remains disabled; generation-mode switches and search enablement are independent.
One running workbench supports repeated searches, fetches and history reads.

CLI, sharing the exact service used by HTTP:

```powershell
python -m finrisk.websearch --db var/websearch/workbench.db status
python -m finrisk.websearch --db var/websearch/workbench.db search "交通银行 季度报告 site:bankcomm.com" --count 3
python -m finrisk.websearch --db var/websearch/workbench.db history
python -m finrisk.websearch --db var/websearch/workbench.db fetch <search-request-id> <candidate-id>
```

Use `--task <task-id>` before the subcommand to bind a request to an existing
task. Omitting it is explicit unbound source preparation; no task is guessed.
Task validation reads the business database in SQLite read-only mode.

## Boundaries and persistence

- Only the query, count and selected candidate URL are sent. No financial
  values, evidence corpus or conversation history are automatically attached.
- Search text is 1–128 characters, count 1–10. One user action permits at most
  one outbound request, with a finite timeout, bounded response and no retries.
- Direct HTTPS to the fixed official service; no implicit system/Jev/public
  proxy, no redirected credential headers and no disabled TLS verification.
- A durable workspace ledger reserves a UUID before dispatch. Reusing that ID
  never issues another call; changed content/scope is a conflict. A process
  interruption remains unknown, not safe-to-retry. At most 100 dispatched or
  outstanding attempts per workspace by default; disabled attempts do not
  consume this dispatch cap. This is an operational bound, not a claimed bill.
- The ledger is `<business-db>.websearch/requests.db`, outside the business
  schema. History is task-filtered and survives restart. Fees are unobserved
  unless provider billing evidence exists; HTTP 200 does not mean free.
- Results retain source URLs, original search metadata, retrieval time and
  request identity. Provider ranking/authority never becomes financial
  confidence or semantic support. Missing publication dates remain unknown.
- Fetch is limited to a recorded candidate in the same task scope. Userinfo,
  local/private IPs, local hostnames, unsafe schemes and nonstandard ports are
  rejected. Web text is rendered with `textContent`, never executed as HTML.
- All returned material remains `candidate`, `semantic_support=unreviewed`,
  `verified_pdf=false`, `publish_eligible=false`. Search/Fetch write no facts,
  calculations, reviews, knowledge index or report eligibility.
- Fetch Markdown is not the PDF's bytes and cannot establish page positions
  or `verified_pdf`. A selected announcement PDF still needs existing N2
  `SourceCache` download, PDF validation, hash/version registration, N3 subject /
  period / table-column checks, and the normal extraction/review path.
- This version adds an explicit product tool. Automatic natural-language tool
  selection, automatic PDF import, model consumption of web candidates and
  platform/MCP connection are separate integration steps, not implied here.

## Financial acceptance and historical mistakes

Test an A-share quarterly report alongside H-share announcements and other
periods; the top search result must not silently become the selected report.
Confirm the issuer, report period, announcement identity and original bytes.
Retrieval success, numerical identity, semantic support and human acceptance
remain separate. This applies the development book's warnings about wrong
business facts being persisted and retrieved material being treated as support.

J1/J2 gain a usable source-discovery entry; J4 gains visible source and failure
states. This does not itself prove J3 platform/MCP use or J5 deployment value.
The initial submission's N1–N7/F1–F7 numbering and human publication gate remain
unchanged. Public development sources are not competition-provided corpus.
