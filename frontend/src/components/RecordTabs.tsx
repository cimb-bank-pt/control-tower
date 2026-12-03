import { Badge, Group, Loader, Stack, Switch, Table, Text } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { tokens } from "../theme";
import type { AuditRow, TicketDetail } from "../types";
import { Mono, fmt } from "../ui";
import { CHECK_WORDS, GOLIVE_WORDS, RISK_WORDS, STEP, TABLE_WORDS } from "../words";

export function ExceptionsList({ ticket }: { ticket: TicketDetail }) {
  if (!ticket.exceptions.length) return <Text fz="sm" c="dimmed">No special permissions asked.</Text>;
  return (
    <Stack gap="sm">
      {ticket.exceptions.map((e) => (
        <div key={e.exception_id} style={{ borderTop: `1px solid ${tokens.rule}`, paddingTop: 8 }}>
          <Group justify="space-between" align="flex-start">
            <Text fz="sm" fw={500} style={{ flex: 1 }}>{e.privilege}</Text>
            <Badge color={e.status === "active" ? "ok" : "ink"}>
              {e.status === "active" ? "Approved" : "Waiting for a decision"}
            </Badge>
          </Group>
          <Text fz="sm" c="dimmed">Why: {e.justification}{e.duration ? ` · for ${e.duration}` : ""}</Text>
          <Text fz="sm" c="dimmed">Responsible: {e.owner?.display_name ?? "—"}</Text>
          {e.status === "active" && (
            <Text fz="sm" c="dimmed">
              Conditions: {e.conditions || "none"} · next review {e.review_date}
            </Text>
          )}
        </div>
      ))}
    </Stack>
  );
}

function shortValue(v: unknown): string {
  if (v === null || v === undefined || v === "") return "nothing";
  if (Array.isArray(v)) return v.join(", ") || "none";
  const s = String(v);
  return /^[0-9a-f]{40}$/.test(s) ? s.slice(0, 10) : s;
}

export function DeployChecks({ ticket }: { ticket: TicketDetail }) {
  const commits = ticket.staged_commits;
  return (
    <Stack gap="lg">
      <div>
        <Text fw={500} mb={6}>Code versions</Text>
        {!commits.length ? (
          <Text fz="sm" c="dimmed">No version sent to testing yet.</Text>
        ) : (
          commits.map((c) => (
            <Group key={c.commit_id + c.recorded_at} gap="sm" py={4}>
              <Mono>{c.commit_id.slice(0, 10)}</Mono>
              <Badge color={c.status === "approved" ? "ok" : c.status === "staged" ? "accent" : "ink"}>
                {c.status === "approved" ? "Approved for production" : c.status === "staged" ? "Current test version" : "Replaced"}
              </Badge>
              <Text fz="xs" c="dimmed">sent by {c.recorded_by?.display_name} · {fmt(c.recorded_at)}</Text>
            </Group>
          ))
        )}
      </div>

      <div>
        <Text fw={500} mb={6}>Deploy requests from the pipeline</Text>
        <Text fz="xs" c="dimmed" mb={6}>
          Before every deploy the pipeline asks Control Tower. It may deploy only if every check passes.
        </Text>
        {!ticket.gate_requests.length ? (
          <Text fz="sm" c="dimmed">The pipeline has not asked yet.</Text>
        ) : (
          <Stack gap="sm">
            {ticket.gate_requests.map((g) => {
              const failed = g.checks.filter((c) => !c.passed);
              const where = g.environment === "staging" ? "testing" : "production";
              return (
                <div key={g.request_id} style={{ borderTop: `1px solid ${tokens.rule}`, paddingTop: 8 }}>
                  <Group gap="sm">
                    <Badge color={g.decision === "allowed" ? "ok" : "warn"}>
                      {g.decision === "allowed" ? "Allowed" : "Blocked"}
                    </Badge>
                    <Text fz="sm">Deploy to {where}</Text>
                    <Text fz="xs" c="dimmed">{fmt(g.requested_at)}</Text>
                    {g.deploy_result && (
                      <Badge color={g.deploy_result === "succeeded" ? "ok" : "warn"}>
                        {g.deploy_result === "succeeded" ? "Deployed" : "Deploy failed"}
                      </Badge>
                    )}
                  </Group>
                  {failed.map((c) => (
                    <Text key={c.name} fz="sm" c="warn" mt={4}>
                      Failed: {CHECK_WORDS[c.name] ?? c.name} — expected {shortValue(c.expected)}, got {shortValue(c.actual)}
                    </Text>
                  ))}
                  {g.decision === "allowed" && (
                    <Text fz="xs" c="dimmed" mt={2}>All {g.checks.length} checks passed.</Text>
                  )}
                </div>
              );
            })}
          </Stack>
        )}
      </div>

      <div>
        <Text fw={500} mb={6}>Sanity checks before the traffic switch</Text>
        {!ticket.sanity_checks.length ? (
          <Text fz="sm" c="dimmed">Run after the production deploy and its quality check.</Text>
        ) : (
          ticket.sanity_checks.map((s, i) => (
            <Group key={i} gap="sm" py={2}>
              <Badge color={s.result === "passed" ? "ok" : s.result === "failed" ? "warn" : "ink"}>
                {s.result === "passed" ? "Passed" : s.result === "failed" ? "Failed" : "Not in scope"}
              </Badge>
              <Text fz="sm">{GOLIVE_WORDS[s.check_name] ?? s.check_name}</Text>
              {s.result === "failed" && s.detail && <Text fz="xs" c="dimmed">{s.detail}</Text>}
            </Group>
          ))
        )}
      </div>
    </Stack>
  );
}

function describe(r: AuditRow): string {
  const what = TABLE_WORDS[r.table_name] ?? r.table_name;
  const verb = r.action === "insert" ? "added" : r.action === "delete" ? "removed" : "changed";
  const fields = Object.keys(r.changes).filter((k) => !k.endsWith("_id") && k !== "created_at");
  return r.action === "update" && fields.length
    ? `${what} ${verb}: ${fields.join(", ").replaceAll("_", " ")}`
    : `${what} ${verb}`;
}

const DECIDED: Record<string, string> = { approved: "Approved", returned: "Sent back", rejected: "Rejected" };

/** Turn one audit row into a plain event, or null when it is only technical detail. */
function plain(r: AuditRow): string | null {
  const c = r.changes as Record<string, [unknown, unknown]>;
  const now = (k: string) => (c[k] ? c[k][1] : undefined);
  switch (r.table_name) {
    case "tickets":
      if (r.action === "insert") return "Started the ticket";
      if (now("status") === "live") return "The agent went live";
      if (now("status") === "rejected") return "The idea was rejected";
      if (c.source_repo) return `Set the code repository: ${now("source_repo")}`;
      if (c.agent_identifier) return `Set the production agent name: ${now("agent_identifier")}`;
      if (c.current_stage && now("current_stage")) return `Moved to: ${STEP[String(now("current_stage"))]?.title}`;
      return null;
    case "approvals": {
      const reason = now("reason");
      const step = STEP[String(now("stage"))]?.title ?? "";
      return `${DECIDED[String(now("decision"))] ?? "Decided"}: ${step}${reason ? ` — “${reason}”` : ""}`;
    }
    case "risk_assessments":
      if (c.final_tier && now("final_tier")) return `Confirmed the risk level: ${RISK_WORDS[String(now("final_tier"))]}`;
      if (c.computed_tier && now("computed_tier")) return `Risk calculated: ${RISK_WORDS[String(now("computed_tier"))]}`;
      return null;
    case "assignments":
      if (c.access_granted_at && now("access_granted_at")) return "Gave the developer access to the repository";
      return r.action === "insert" ? "Named a person for a step" : null;
    case "agent_configs":
      if (c.submitted_at && now("submitted_at")) return "Sent the build description for review";
      if (c.production_budget && now("production_budget")) return `Set the production budget: ${now("production_budget")}`;
      return null;
    case "config_environments":
      return r.action === "insert"
        ? `Recorded the ${now("environment") === "production" ? "production" : "testing"} setup`
        : "Updated a setup record";
    case "staged_commits":
      if (r.action === "insert") return `Sent version ${String(now("commit_id")).slice(0, 10)} to testing`;
      if (now("status") === "approved") return "Approved the tested version for production";
      return null;
    case "exceptions":
      if (r.action === "insert") return `Asked for a special permission: ${now("privilege")}`;
      if (now("status") === "active") return "Approved a special permission";
      return null;
    case "gate_requests":
      if (r.action === "insert")
        return `Pipeline asked to deploy to ${now("environment") === "production" ? "production" : "testing"}: ${now("decision") === "allowed" ? "allowed" : "blocked"}`;
      if (c.deploy_result) return `Pipeline reported the deploy: ${now("deploy_result") === "succeeded" ? "succeeded" : "failed"}`;
      return null;
    case "sanity_checks":
      return "Ran the final go-live check";
    default:
      return null;
  }
}

export function History({ ticket }: { ticket: TicketDetail }) {
  const [all, setAll] = useState(false);
  const audit = useQuery({
    queryKey: ["audit", ticket.ticket_id],
    queryFn: () => api<AuditRow[]>(`/api/v1/tickets/${ticket.ticket_id}/audit`),
  });
  if (audit.isLoading) return <Loader size="sm" />;
  const rows = (audit.data ?? [])
    .map((r) => ({ r, text: all ? describe(r) : plain(r) }))
    .filter((x): x is { r: AuditRow; text: string } => !!x.text)
    .filter((x, i, arr) => all || i === 0 || x.text !== arr[i - 1].text);
  return (
    <>
      <Group justify="space-between" mb="xs">
        <Text fz="xs" c="dimmed">Recorded automatically. Nobody can edit or delete it.</Text>
        <Switch size="xs" label="Show every technical change" checked={all}
          onChange={(e) => setAll(e.currentTarget.checked)} />
      </Group>
      <Table>
        <Table.Tbody>
          {rows.map(({ r, text }) => (
            <Table.Tr key={r.log_id}>
              <Table.Td fz="xs" c="dimmed" w={160}>{fmt(r.changed_at)}</Table.Td>
              <Table.Td fz="sm" w={170}>
                {r.changed_by?.display_name ?? (r.actor_type === "pipeline" ? "Deploy pipeline" : "System")}
                {r.acted_by && (
                  <Text fz="xs" c="dimmed">acted by {r.acted_by.display_name}</Text>
                )}
              </Table.Td>
              <Table.Td fz="sm">{text}</Table.Td>
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
    </>
  );
}
