import {
  Alert,
  Button,
  Checkbox,
  Group,
  NumberInput,
  Paper,
  Select,
  Stack,
  Text,
  TextInput,
  Textarea,
} from "@mantine/core";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { api, fieldErrors, setActAs } from "../api";
import { tokens } from "../theme";
import type { TicketDetail } from "../types";
import { KeyValues, Missing, Mono, RequiredNote, notifyError, useMe, useReference } from "../ui";
import { PERSONAL_DATA_WORDS, RISK_WORDS, ROLE_WORDS, STEP } from "../words";
import { BuildForm, BuildSummary } from "./BuildTab";
import { PipelineRun, evalSummary, pipelineActive } from "./Pipeline";
import { EnvForm, EnvSummary } from "./EnvironmentsTab";
import { QuestionnaireForm, RiskBadge, RiskSummary } from "./RiskTab";
import { type StepReq, useStep } from "./shared";

/** Approve + "Send back" (+ "Reject") with an inline reason box. */
function Decide({
  ticket,
  approveLabel,
  approve,
  missing = [],
}: {
  ticket: TicketDetail;
  approveLabel: string;
  approve: () => StepReq;
  missing?: string[];
}) {
  const step = useStep(ticket);
  const actions = ticket.allowed_actions;
  const back = actions.find((a) => a.action === "return");
  const canReject = actions.some((a) => a.action === "reject");
  const [mode, setMode] = useState<null | "return" | "reject">(null);
  const [reason, setReason] = useState("");
  const [target, setTarget] = useState<string | null>(back?.return_targets[0] ?? null);

  return (
    <Stack gap="sm">
      {mode === null ? (
        <Stack gap="sm">
        <Missing items={missing} verb="To approve it" />
        <Group>
          <Button disabled={missing.length > 0} loading={step.isPending} onClick={() => step.mutate(approve())}>
            {approveLabel}
          </Button>
          {back && <Button variant="outline" onClick={() => setMode("return")}>Send back</Button>}
          {canReject && <Button variant="subtle" color="warn" onClick={() => setMode("reject")}>Reject the idea</Button>}
        </Group>
        </Stack>
      ) : (
        <Paper p="md">
          <Stack gap="sm">
            <Text fw={500}>{mode === "reject" ? "Reject the idea" : "Send it back"}</Text>
            {mode === "return" && back && back.return_targets.length > 1 && (
              <Select
                label="Send back to"
                value={target}
                onChange={setTarget}
                data={back.return_targets.map((s) => ({ value: s, label: STEP[s]?.title ?? s }))}
              />
            )}
            <Textarea
              label="Reason"
              description="The owner and the developer will see it."
              withAsterisk
              autosize
              minRows={2}
              value={reason}
              onChange={(e) => setReason(e.currentTarget.value)}
            />
            <Group>
              <Button
                color={mode === "reject" ? "warn" : "accent"}
                disabled={!reason.trim()}
                loading={step.isPending}
                onClick={() =>
                  step.mutate({
                    action: mode,
                    reason,
                    return_to: mode === "return" ? target : null,
                    ok: mode === "reject" ? "Idea rejected" : "Sent back",
                  })
                }
              >
                {mode === "reject" ? "Reject" : "Send back"}
              </Button>
              <Button variant="subtle" onClick={() => setMode(null)}>Cancel</Button>
            </Group>
          </Stack>
        </Paper>
      )}
    </Stack>
  );
}

/** Stage 9: the developer sends a wrong testing setup back to the Platform Engineer (stage 8). */
function SendBackToSetup({ ticket }: { ticket: TicketDetail }) {
  const step = useStep(ticket);
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  if (!ticket.allowed_actions.some((a) => a.action === "return")) return null;
  if (!open) {
    return (
      <Group>
        <Button variant="subtle" size="xs" onClick={() => setOpen(true)}>
          The testing setup is wrong? Send it back to the Platform Engineer
        </Button>
      </Group>
    );
  }
  return (
    <Paper p="md">
      <Stack gap="sm">
        <Text fw={500}>Send back to the testing setup (step 8)</Text>
        <Textarea label="Reason" withAsterisk autosize minRows={2} value={reason}
          description="The Platform Engineer sees it. The version you sent is dropped; send it again after step 8."
          onChange={(e) => setReason(e.currentTarget.value)} />
        <Group>
          <Button disabled={!reason.trim()} loading={step.isPending}
            onClick={() => step.mutate({ action: "return", reason, return_to: "8", ok: "Sent back to the testing setup" })}>
            Send back
          </Button>
          <Button variant="subtle" onClick={() => setOpen(false)}>Cancel</Button>
        </Group>
      </Stack>
    </Paper>
  );
}

function IdeaForm({ ticket }: { ticket: TicketDetail }) {
  const ref = useReference();
  const step = useStep(ticket);
  const [title, setTitle] = useState(ticket.title);
  const [description, setDescription] = useState(ticket.description);
  const [bu, setBu] = useState(ticket.business_unit?.business_unit_id ?? null);
  const save = { path: `/api/v1/tickets/${ticket.ticket_id}`, method: "PATCH",
    body: { title, description, business_unit_id: bu } };
  const errs = fieldErrors(step.error);
  const forSave = [
    ...(title.trim().length >= 3 ? [] : ["An agent name (3 characters or more)"]),
    ...(bu ? [] : ["A business unit"]),
  ];
  const missing = [...forSave, ...(description.trim() ? [] : ["What it should do, and why"])];
  return (
    <Stack>
      <RequiredNote />
      <TextInput label="Agent name" withAsterisk value={title} error={errs.title}
        onChange={(e) => setTitle(e.currentTarget.value)} />
      <Textarea label="What should it do, and why?" withAsterisk autosize minRows={4} value={description}
        error={errs.description} onChange={(e) => setDescription(e.currentTarget.value)} />
      <Select label="Business unit" withAsterisk value={bu} onChange={setBu} error={errs.business_unit_id}
        data={(ref.data?.business_units ?? []).map((b) => ({ value: b.business_unit_id, label: b.name }))} />
      <Missing items={missing} />
      <Group>
        <Button loading={step.isPending} disabled={missing.length > 0}
          onClick={() => step.mutate({ save, action: "submit", ok: "Sent for approval" })}>
          Send for approval
        </Button>
        <Button variant="subtle" disabled={forSave.length > 0}
          onClick={() => step.mutate({ save, ok: "Draft saved. You can finish it later." })}>Save and finish later</Button>
      </Group>
    </Stack>
  );
}

function Body({ ticket }: { ticket: TicketDetail }) {
  const s = ticket.current_stage!;
  const step = useStep(ticket);
  const [finalTier, setFinalTier] = useState<string | null>(ticket.risk?.computed_tier ?? null);
  const [override, setOverride] = useState("");
  const [dev, setDev] = useState<string | null>(null);
  const [repo, setRepo] = useState(ticket.source_repo ?? "");
  const [access, setAccess] = useState(true);
  const [commit, setCommit] = useState("");
  const [otherVersion, setOtherVersion] = useState(false);
  const [budget, setBudget] = useState<number | string>("");
  const [editProd, setEditProd] = useState(false);
  const pending = ticket.exceptions.filter((e) => !e.decided_at);
  const [decisions, setDecisions] = useState<Record<string, { conditions: string; review_date: string }>>({});
  const developers = useQuery({
    queryKey: ["users", "developer"],
    queryFn: () => api<{ user_id: string; display_name: string }[]>("/api/v1/users?role=developer"),
    enabled: s === "5",
  });
  const current = ticket.staged_commits.find((c) => c.status === "staged" || c.status === "approved");

  switch (s) {
    case "1":
      return <IdeaForm ticket={ticket} />;
    case "2":
      return (
        <Stack>
          <KeyValues rows={[
            ["Idea", <Text fz="sm" style={{ whiteSpace: "pre-wrap" }}>{ticket.description}</Text>],
            ["Business unit", ticket.business_unit?.name],
            ["Raised by", ticket.owner?.display_name],
          ]} />
          <Decide ticket={ticket} approveLabel="Approve the idea" approve={() => ({ action: "approve", ok: "Idea approved" })} />
        </Stack>
      );
    case "3":
      return <QuestionnaireForm ticket={ticket} />;
    case "4": {
      const computed = ticket.risk?.computed_tier ?? "tier_2";
      const changed = finalTier !== computed;
      return (
        <Stack>
          <RiskSummary ticket={ticket} />
          <Select label="Risk level" w={260} value={finalTier} onChange={setFinalTier}
            data={Object.entries(RISK_WORDS).map(([value, label]) => ({ value, label }))} />
          {changed && (
            <Textarea label="Why are you changing the calculated level?" withAsterisk
              description="Required when you change the level. It is kept for audit." value={override}
              onChange={(e) => setOverride(e.currentTarget.value)} />
          )}
          <Decide ticket={ticket} approveLabel="Confirm risk level"
            missing={changed && !override.trim() ? ["A reason for changing the calculated level"] : []}
            approve={() => ({ action: "finalise", data: { final_tier: finalTier, override_reason: override || null }, ok: "Risk level confirmed" })} />
        </Stack>
      );
    }
    case "5":
      return (
        <Group align="flex-end">
          <Select label="Developer" withAsterisk w={300} searchable value={dev} onChange={setDev}
            data={(developers.data ?? []).map((u) => ({ value: u.user_id, label: u.display_name }))} />
          <Button disabled={!dev} loading={step.isPending}
            onClick={() => step.mutate({ action: "assign_developer", data: { user_id: dev }, ok: "Developer assigned" })}>
            Assign
          </Button>
        </Group>
      );
    case "6":
      return <BuildForm ticket={ticket} />;
    case "6a":
      return (
        <Stack>
          <KeyValues rows={[
            ["Personal data", PERSONAL_DATA_WORDS[ticket.build?.personal_data_level ?? "none"]],
            ["Data it reads or writes", ticket.build?.data_sources.map((d) => `${d.source_name} (${d.access_mode === "read" ? "reads" : "writes"})`).join("; ") || "None"],
            ["What it does", ticket.build?.purpose],
          ]} />
          <Decide ticket={ticket} approveLabel="Approve personal data use" approve={() => ({ action: "approve", ok: "Privacy review approved" })} />
        </Stack>
      );
    case "6b":
      return (
        <Stack>
          {pending.map((e) => (
            <Paper key={e.exception_id} p="md">
              <Text fw={500}>{e.privilege}</Text>
              <Text fz="sm" c="dimmed" mb="sm">Why: {e.justification}{e.duration ? ` · for ${e.duration}` : ""} · responsible: {e.owner?.display_name}</Text>
              <Group grow>
                <TextInput label="Conditions (optional)" value={decisions[e.exception_id]?.conditions ?? ""}
                  onChange={(ev) => { const v = ev.currentTarget.value; setDecisions({ ...decisions, [e.exception_id]: { review_date: decisions[e.exception_id]?.review_date ?? "", conditions: v } }); }} />
                <TextInput label="Review again on" withAsterisk type="date" value={decisions[e.exception_id]?.review_date ?? ""}
                  onChange={(ev) => { const v = ev.currentTarget.value; setDecisions({ ...decisions, [e.exception_id]: { conditions: decisions[e.exception_id]?.conditions ?? "", review_date: v } }); }} />
              </Group>
            </Paper>
          ))}
          <Decide ticket={ticket} approveLabel="Approve these permissions"
            missing={pending.filter((e) => !decisions[e.exception_id]?.review_date).map((e) => `A review date for: ${e.privilege}`)}
            approve={() => ({ action: "approve", ok: "Permissions approved",
              data: { decisions: pending.map((e) => ({ exception_id: e.exception_id, ...decisions[e.exception_id] })) } })} />
        </Stack>
      );
    case "7":
      return (
        <Stack>
          <BuildSummary ticket={ticket} />
          <TextInput label="Code repository for this agent" withAsterisk placeholder="AIP/aix-agent-financial-advisor"
            description="Deploys are allowed only from this repository." value={repo} onChange={(e) => setRepo(e.currentTarget.value)} />
          <Checkbox label="The developer has access to the repository" checked={access} onChange={(e) => setAccess(e.currentTarget.checked)} />
          <Decide ticket={ticket} approveLabel="Approve the design"
            missing={repo.trim() ? [] : ["The code repository for this agent"]}
            approve={() => ({ action: "approve", data: { source_repo: repo, grant_access: access }, ok: "Design approved" })} />
        </Stack>
      );
    case "8":
      return <EnvForm ticket={ticket} environment="staging" />;
    case "9": {
      const running = pipelineActive(ticket.pipeline);
      if (current && !otherVersion) {
        return (
          <Stack>
            <PipelineRun ticket={ticket} />
            {!running && (
              <Group>
                <Button variant="subtle" size="xs" onClick={() => setOtherVersion(true)}>Send a different version instead</Button>
              </Group>
            )}
          </Stack>
        );
      }
      return (
        <Stack>
          {current && <PipelineRun ticket={ticket} />}
          <Group align="flex-end">
            <TextInput label={current ? "A different code version (full Git commit ID)" : "Code version to test (full Git commit ID)"}
              withAsterisk placeholder="for example 3f9c…" w={420} ff="monospace" value={commit}
              description={`${commit.length} of 40 characters${commit && !/^[0-9a-f]*$/i.test(commit) ? " — use only 0–9 and a–f" : ""}`}
              onChange={(e) => setCommit(e.currentTarget.value.trim())} />
            <Button disabled={!/^[0-9a-f]{40}$/i.test(commit) || running} loading={step.isPending}
              onClick={() => step.mutate(
                { action: "record_commit", data: { commit_id: commit }, ok: "Version sent. The pipeline deploys it to testing now." },
                { onSuccess: () => { setCommit(""); setOtherVersion(false); } },
              )}>
              Send to testing
            </Button>
            {current && <Button variant="subtle" onClick={() => setOtherVersion(false)}>Cancel</Button>}
          </Group>
          <Text fz="xs" c="dimmed">You send the version once. The pipeline then builds, checks and deploys it by itself.</Text>
          <SendBackToSetup ticket={ticket} />
        </Stack>
      );
    }
    case "10":
    case "10a": {
      const lastEval = ticket.eval_runs.find((e) => e.phase === "staging" && e.decision === "passed");
      return (
        <Stack>
          <Text fz="sm">
            Version in testing: <Mono>{current?.commit_id.slice(0, 10) ?? "—"}</Mono> — deployed by the pipeline.
          </Text>
          {lastEval && (
            <Stack gap={4}>
              <Text fz="sm">Quality check: {evalSummary(lastEval)}</Text>
              {lastEval.not_passed.length > 0 && (
                <Text fz="xs" c="dimmed">
                  Cases that did not pass: {lastEval.not_passed.map((c) => c.case_id).join(", ")}
                </Text>
              )}
            </Stack>
          )}
          {s === "10a" && <BuildSummary ticket={ticket} />}
          <Decide ticket={ticket} approveLabel={s === "10" ? "Approve quality" : "Approve for production"}
            approve={() => ({ action: "approve", ok: "Approved" })} />
        </Stack>
      );
    }
    case "11":
      return (
        <Stack>
          <Text fz="sm">
            You approve this exact version for production: <Mono>{current?.commit_id.slice(0, 10) ?? "—"}</Mono>
          </Text>
          <NumberInput label="Monthly production budget (optional)" description="Empty = the default budget." w={300} min={0} value={budget} onChange={setBudget} />
          <Decide ticket={ticket} approveLabel="Approve go-live"
            approve={() => ({ action: "approve", data: { production_budget: budget === "" ? null : budget }, ok: "Go-live approved" })} />
        </Stack>
      );
    case "12": {
      const prod = ticket.environments.production;
      const failed = ticket.pipeline?.release?.state === "sanity_failed";
      if (!prod || !prod.confirmed_at || editProd) return <EnvForm ticket={ticket} environment="production" />;
      return (
        <Stack>
          {failed && (
            <Alert color="warn" variant="light">
              The sanity check failed. Users stay on the current version. Fix the setup, then run the check again.
            </Alert>
          )}
          <PipelineRun ticket={ticket} />
          <EnvSummary env={prod} />
          <Group>
            {failed && (
              <Button loading={step.isPending} onClick={() => step.mutate({ action: "rerun_sanity", ok: "Go-live check run again" })}>
                Run the sanity check again
              </Button>
            )}
            <Button variant="outline" onClick={() => setEditProd(true)}>Edit the production setup</Button>
          </Group>
        </Stack>
      );
    }
    default:
      return null;
  }
}

function Waiting({ ticket }: { ticket: TicketDetail }) {
  const role = ticket.waiting_for_role ?? "";
  const s = ticket.current_stage!;
  let person: { display_name: string; email: string } | null = ticket.assignments[role] ?? null;
  if (s === "1" || s === "3" || s === "5") person = ticket.owner;
  if (s === "6" || s === "9") person = ticket.assignments.developer ?? null;
  const holders = useQuery({
    queryKey: ["users", role],
    queryFn: () => api<{ display_name: string; email: string }[]>(`/api/v1/users?role=${role}`),
    enabled: !!role && !person,
  });
  const who = person?.display_name;
  const names = who ?? (holders.data ?? []).map((u) => u.display_name).join(", ");
  return (
    <Stack gap="xs">
      <Text>{STEP[s]?.waiting}</Text>
      <Text fz="sm" c="dimmed">
        Who can do it: {names || `anyone with the ${ROLE_WORDS[role] ?? role} role`}
        {!who && names ? ` (${ROLE_WORDS[role]})` : ""}
      </Text>
      <ActAsStepOwner role={role} person={person ?? holders.data?.[0] ?? null} />
      {(s === "9" || s === "12") && ticket.pipeline && <PipelineRun ticket={ticket} />}
    </Stack>
  );
}

/** Demo mode: one click switches "Acting as" to the person who owns this step. */
function ActAsStepOwner({ role, person }: { role: string; person: { display_name: string; email: string } | null }) {
  const me = useMe();
  const qc = useQueryClient();
  const domain = me.data?.act_as.domain;
  if (!me.data?.act_as.available || !person || !domain || !person.email.endsWith(`@${domain}`)) return null;
  return (
    <Group>
      <Button size="xs" variant="outline" onClick={() => { setActAs(person.email); qc.invalidateQueries(); }}>
        Act as {person.display_name} ({ROLE_WORDS[role] ?? role}) for this step
      </Button>
    </Group>
  );
}

/** A live agent: its owner or developer opens a new version (design doc 3.4). */
function StartVersion({ ticket }: { ticket: TicketDetail }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  if (!ticket.can_start_version) return null;
  const start = async () => {
    setBusy(true);
    try {
      const t = await api<TicketDetail>(`/api/v1/tickets/${ticket.ticket_id}/versions`, { method: "POST", body: { reason } });
      qc.setQueryData(["ticket", ticket.ticket_id], t);
      qc.invalidateQueries({ queryKey: ["tickets"] });
    } catch (err) {
      notifyError(err);
    } finally {
      setBusy(false);
    }
  };
  if (!open) return <Group><Button variant="outline" onClick={() => setOpen(true)}>Start a new version</Button></Group>;
  return (
    <Paper p="md">
      <Stack gap="sm">
        <Text fw={500}>Start a new version</Text>
        <Text fz="xs" c="dimmed">
          The live version keeps serving users. The new version starts at the build form (step 6) and goes
          through the reviews, testing and go-live steps again.
        </Text>
        <Textarea label="Why does the agent change?" withAsterisk autosize minRows={2} value={reason}
          onChange={(e) => setReason(e.currentTarget.value)} />
        <Group>
          <Button disabled={!reason.trim()} loading={busy} onClick={start}>Start the new version</Button>
          <Button variant="subtle" onClick={() => setOpen(false)}>Cancel</Button>
        </Group>
      </Stack>
    </Paper>
  );
}

export function NextStep({ ticket }: { ticket: TicketDetail }) {
  const s = ticket.current_stage;
  const canAct = ticket.allowed_actions.length > 0;
  let heading: string;
  let body: ReactNode;

  if (ticket.status === "live" && !s) {
    heading = "This agent is live";
    body = (
      <Stack gap="xs">
        <Group gap="sm"><RiskBadge tier={ticket.risk_tier} /><Text fz="sm">Version {ticket.live_version_number} · code <Mono>{ticket.config?.approved_commit_id?.slice(0, 10)}</Mono></Text></Group>
        <Text fz="sm" c="dimmed">Every approval and check is listed below.</Text>
        <StartVersion ticket={ticket} />
      </Stack>
    );
  } else if (ticket.status === "rejected") {
    const last = [...ticket.approvals].reverse().find((a) => a.decision === "rejected");
    heading = "This idea was rejected";
    body = <Text fz="sm">{last ? `${last.approver?.display_name}: “${last.reason}”` : ""}</Text>;
  } else if (canAct && s) {
    heading = STEP[s]?.title ?? "Your step";
    body = (
      <Stack gap="md">
        <Text>
          {s === "9" && ticket.staged_commits.some((c) => c.status === "staged")
            ? "Your version is sent. The pipeline builds, checks and deploys it. You do not need to do anything now."
            : s === "12" && ticket.pipeline
              ? "Production is recorded. The pipelines deploy the approved version at 0%, run the quality and sanity checks, then switch traffic."
              : STEP[s]?.you}
        </Text>
        <Body key={`${s}-${ticket.config?.status}`} ticket={ticket} />
      </Stack>
    );
  } else {
    heading = s ? STEP[s]?.title ?? "In progress" : "In progress";
    body = <Waiting ticket={ticket} />;
  }

  const changing = ticket.status === "live" && !!s;
  return (
    <div style={{ border: `1px solid ${canAct ? tokens.accent : tokens.rule}`, borderLeft: `3px solid ${canAct ? tokens.accent : tokens.rule}`, padding: 24, background: tokens.paper2 }}>
      <Text ff="monospace" fz={11} tt="uppercase" mb={6} style={{ letterSpacing: "0.14em", color: canAct ? tokens.accent : tokens.muted }}>
        {canAct ? "Your next step" : (ticket.status === "live" && !s) || ticket.status === "rejected" ? "Status" : "Now"}
      </Text>
      <Text fz={22} fw={500} mb="sm" style={{ letterSpacing: "-0.02em" }}>{heading}</Text>
      {changing && (
        <Text fz="sm" c="dimmed" mb="sm">
          Live: version {ticket.live_version_number} serves users. Version {ticket.config?.version_number} is in
          progress{ticket.config?.change_reason ? `: ${ticket.config.change_reason}` : ""}.
        </Text>
      )}
      {body}
    </div>
  );
}
