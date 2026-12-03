import {
  ActionIcon,
  Alert,
  Button,
  FileInput,
  Group,
  MultiSelect,
  NumberInput,
  Paper,
  Radio,
  SegmentedControl,
  Select,
  Stack,
  Text,
  TextInput,
  Textarea,
} from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { api, fieldErrors } from "../api";
import type { TicketDetail, TicketSummary } from "../types";
import { FieldError, KeyValues, Missing, RequiredNote, useReference } from "../ui";
import { PERSONAL_DATA_WORDS, RISK_WORDS } from "../words";
import { useStep, useTicketMutation } from "./shared";

type Tool = { registry_entry: string | null; requested_tool_text: string | null; access_mode: string; access_reason: string | null };
type Source = { source_name: string; access_mode: string };
type Ex = { privilege: string; justification: string; duration: string | null; owner_id: string | null };

function Remove({ onClick }: { onClick: () => void }) {
  return (
    <ActionIcon variant="subtle" color="warn" onClick={onClick} aria-label="Remove">
      ×
    </ActionIcon>
  );
}

/** One question: a red * when required, "(optional)" when not, and the server's note under it. */
export function Question({ title, hint, required, error, children }: {
  title: string; hint?: string; required?: boolean; error?: string; children: React.ReactNode;
}) {
  const id = useId();
  return (
    <Stack gap={6} role="group" aria-labelledby={id}>
      <Text fw={500} id={id}>
        {title}
        {required ? <Text span c="warn"> *</Text> : <Text span c="dimmed" fw={400} fz="sm"> (optional)</Text>}
      </Text>
      {hint && <Text fz="xs" c="dimmed" mt={-4}>{hint}</Text>}
      {children}
      <FieldError message={error} />
    </Stack>
  );
}

const filled = (v: string | null | undefined) => !!(v ?? "").trim();

/** Step 6: the developer describes the agent; one button saves and sends for review. */
export function BuildForm({ ticket }: { ticket: TicketDetail }) {
  const ref = useReference();
  const b = ticket.build;
  const users = useQuery({
    queryKey: ["users", "all"],
    queryFn: () => api<{ user_id: string; display_name: string }[]>("/api/v1/users"),
  });
  const tickets = useQuery({
    queryKey: ["tickets", "all"],
    queryFn: () => api<TicketSummary[]>("/api/v1/tickets?scope=all"),
  });
  const [purpose, setPurpose] = useState(b?.purpose ?? "");
  const [models, setModels] = useState<string[]>(b?.model_ids ?? []);
  const [tools, setTools] = useState<Tool[]>(b?.tools ?? []);
  const [peers, setPeers] = useState<string[]>(b?.called_ticket_ids ?? []);
  const [sources, setSources] = useState<Source[]>(b?.data_sources ?? []);
  const [permissions, setPermissions] = useState(b?.permissions_requested ?? "");
  const [pd, setPd] = useState<string | null>(b?.personal_data_level ?? null);
  const [budget, setBudget] = useState<number | string>(b?.requested_budget ?? "");
  const [exceptions, setExceptions] = useState<Ex[]>(
    ticket.exceptions.filter((e) => !e.decided_at).map((e) => ({
      privilege: e.privilege, justification: e.justification, duration: e.duration, owner_id: e.owner_id,
    })),
  );
  const upload = useTicketMutation(ticket.ticket_id, "Design document uploaded");
  const step = useStep(ticket);
  const errs = { ...fieldErrors(upload.error), ...fieldErrors(step.error) };

  const tier = ticket.risk_tier ?? "tier_2";
  const residency = ref.data?.residency;
  const restricted = (residency?.onshore_only ?? true) || tier === "tier_2";
  const allowed = residency?.allowed_regions[tier] ?? [];
  const regionOk = (region: string) => !restricted || allowed.includes(region);
  const modelData = (ref.data?.models ?? []).map((m) => ({
    value: m.model_id,
    label: `${m.name} — runs in ${m.region}${regionOk(m.region) ? "" : " (not allowed for this risk level)"}`,
  }));
  const badModels = (ref.data?.models ?? []).filter((m) => models.includes(m.model_id) && !regionOk(m.region));
  const registry = (ref.data?.registry_catalog ?? []).map((r) => ({ value: r.ref, label: r.name }));

  // A row the developer started but did not finish blocks every save.
  const exTouched = exceptions.filter((e) => filled(e.privilege) || filled(e.justification) || filled(e.duration) || e.owner_id);
  const toolUnnamed = tools.some((t) => !filled(t.registry_entry) && !filled(t.requested_tool_text));
  const exIncomplete = exTouched.some((e) => !filled(e.privilege) || !filled(e.justification) || !e.owner_id);
  const blocking = [
    ...(toolUnnamed ? ["A name for each tool (or remove the empty tool)"] : []),
    ...(exIncomplete ? ["What, why and who is responsible for each special permission (or remove it)"] : []),
  ];
  const missing = [
    ...(filled(purpose) ? [] : ["What the agent does and who will use it"]),
    ...(models.length ? [] : ["At least one AI model"]),
    ...(badModels.length ? [`Remove the AI models not allowed for this risk level: ${badModels.map((m) => m.name).join(", ")}`] : []),
    ...(filled(permissions) ? [] : ["The cloud access it needs"]),
    ...(pd ? [] : ["An answer about personal data"]),
    ...(b?.solution_doc ? [] : ["The design document"]),
    ...blocking,
  ];

  const save = {
    path: `/api/v1/tickets/${ticket.ticket_id}/build`, method: "PUT",
    body: {
      purpose, model_ids: models, tools, called_ticket_ids: peers,
      data_sources: sources.filter((s) => filled(s.source_name)), permissions_requested: permissions,
      personal_data_level: pd, requested_budget: budget === "" ? null : budget,
      exceptions: exTouched,
    },
  };
  const uploadFile = (file: File | null) => {
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    upload.mutate({ path: `/api/v1/tickets/${ticket.ticket_id}/solution-doc`, form: fd });
  };

  return (
    <Stack gap="xl">
      <RequiredNote />

      <Question required title="What does the agent do, and who will use it?" error={errs.purpose}>
        <Textarea autosize minRows={3} value={purpose} onChange={(e) => setPurpose(e.currentTarget.value)} />
      </Question>

      <Question required title="Which AI models will it use?" error={errs.model_ids}
        hint={`This agent is ${RISK_WORDS[tier]}. ${restricted ? `Allowed regions: ${allowed.join(", ") || "none"}.` : "Any region is allowed."}`}>
        <MultiSelect data={modelData} value={models} onChange={setModels} placeholder="Choose one or more" />
      </Question>

      <Question required title="What cloud access does it need?" error={errs.permissions_requested}
        hint="In plain words. For example: read the knowledge base, write chat sessions.">
        <Textarea autosize minRows={2} value={permissions} onChange={(e) => setPermissions(e.currentTarget.value)} />
      </Question>

      <Question required title="Does it handle personal data?" error={errs.personal_data_level}
        hint="If yes, the Privacy Officer reviews it.">
        <Radio.Group value={pd} onChange={setPd}>
          <Group gap="lg">
            {Object.entries(PERSONAL_DATA_WORDS).map(([value, label]) => <Radio key={value} value={value} label={label} />)}
          </Group>
        </Radio.Group>
      </Question>

      <Question required title="Design document" error={errs.solution_doc}
        hint="PDF, Word, Markdown or text. It uploads as soon as you choose it.">
        <Group align="center">
          <FileInput w={320} accept=".pdf,.docx,.md,.txt" clearable={false} onChange={uploadFile}
            placeholder={b?.solution_doc ? "Choose a new file to replace it" : "Choose a file"} disabled={upload.isPending} />
          {upload.isPending && <Text fz="sm" c="dimmed">Uploading…</Text>}
          {!upload.isPending && b?.solution_doc && <Text fz="sm" c="ok">Uploaded: {b.solution_doc.filename}</Text>}
        </Group>
      </Question>

      <Question title="Which tools or systems does it call?" error={errs.tools}
        hint="Pick each tool from the registry, or describe a new one.">
        {tools.map((t, i) => (
          <Paper key={i} p="sm">
            <Stack gap="xs">
              <Group grow>
                <Select placeholder="From the registry" data={registry} clearable value={t.registry_entry}
                  onChange={(v) => setTools(tools.map((x, j) => (j === i ? { ...x, registry_entry: v } : x)))} />
                <TextInput placeholder="…or describe a new tool" value={t.requested_tool_text ?? ""}
                  onChange={(e) => { const v = e.currentTarget.value; setTools(tools.map((x, j) => (j === i ? { ...x, requested_tool_text: v || null } : x))); }} />
              </Group>
              <Group align="flex-end" wrap="nowrap">
                <SegmentedControl size="xs"
                  data={[{ value: "user_oauth", label: "Acts as the signed-in user" }, { value: "agent_identity", label: "Acts as the agent" }]}
                  value={t.access_mode} onChange={(v) => setTools(tools.map((x, j) => (j === i ? { ...x, access_mode: v } : x)))} />
                <TextInput placeholder="Why this access (optional)" style={{ flex: 1 }} value={t.access_reason ?? ""}
                  onChange={(e) => { const v = e.currentTarget.value; setTools(tools.map((x, j) => (j === i ? { ...x, access_reason: v } : x))); }} />
                <Remove onClick={() => setTools(tools.filter((_, j) => j !== i))} />
              </Group>
            </Stack>
          </Paper>
        ))}
        <Group><Button size="xs" variant="subtle" onClick={() => setTools([...tools, { registry_entry: null, requested_tool_text: null, access_mode: "agent_identity", access_reason: "" }])}>+ Add a tool</Button></Group>
      </Question>

      <Question title="Does it call other agents?" error={errs.called_ticket_ids}>
        <MultiSelect placeholder="No other agents"
          data={(tickets.data ?? []).filter((t) => t.ticket_id !== ticket.ticket_id).map((t) => ({ value: t.ticket_id, label: t.title }))}
          value={peers} onChange={setPeers} />
      </Question>

      <Question title="What data does it read or write?" error={errs.data_sources}>
        {sources.map((s, i) => (
          <Group key={i} wrap="nowrap">
            <TextInput style={{ flex: 1 }} value={s.source_name} placeholder="For example: product documents"
              onChange={(e) => { const v = e.currentTarget.value; setSources(sources.map((x, j) => (j === i ? { ...x, source_name: v } : x))); }} />
            <SegmentedControl size="xs" data={[{ value: "read", label: "Reads" }, { value: "write", label: "Writes" }]} value={s.access_mode}
              onChange={(v) => setSources(sources.map((x, j) => (j === i ? { ...x, access_mode: v } : x)))} />
            <Remove onClick={() => setSources(sources.filter((_, j) => j !== i))} />
          </Group>
        ))}
        <Group><Button size="xs" variant="subtle" onClick={() => setSources([...sources, { source_name: "", access_mode: "read" }])}>+ Add a data source</Button></Group>
      </Question>

      <Question title="Does it need any special permission beyond the normal rules?" error={errs.exceptions}
        hint="AI Governance decides on each request. If you add one, fill in what, why and who is responsible.">
        {exceptions.map((e, i) => (
          <Paper key={i} p="sm">
            <Stack gap="xs">
              <TextInput label="What is needed" withAsterisk value={e.privilege}
                onChange={(ev) => { const v = ev.currentTarget.value; setExceptions(exceptions.map((x, j) => (j === i ? { ...x, privilege: v } : x))); }} />
              <TextInput label="Why it is needed" withAsterisk value={e.justification}
                onChange={(ev) => { const v = ev.currentTarget.value; setExceptions(exceptions.map((x, j) => (j === i ? { ...x, justification: v } : x))); }} />
              <Group grow align="flex-end">
                <TextInput label="For how long (optional)" value={e.duration ?? ""}
                  onChange={(ev) => { const v = ev.currentTarget.value; setExceptions(exceptions.map((x, j) => (j === i ? { ...x, duration: v } : x))); }} />
                <Select label="Who is responsible" withAsterisk searchable data={(users.data ?? []).map((u) => ({ value: u.user_id, label: u.display_name }))}
                  value={e.owner_id} onChange={(v) => setExceptions(exceptions.map((x, j) => (j === i ? { ...x, owner_id: v } : x)))} />
                <Group justify="flex-end" style={{ flexGrow: 0 }}><Remove onClick={() => setExceptions(exceptions.filter((_, j) => j !== i))} /></Group>
              </Group>
            </Stack>
          </Paper>
        ))}
        <Group><Button size="xs" variant="subtle" onClick={() => setExceptions([...exceptions, { privilege: "", justification: "", duration: "", owner_id: null }])}>+ Ask for a special permission</Button></Group>
      </Question>

      <Question title="Monthly AI budget for testing" hint="Leave it empty to use the default budget." error={errs.requested_budget}>
        <NumberInput min={0} w={220} value={budget} onChange={setBudget} />
      </Question>

      {pd && pd !== "none" && (
        <Alert color="accent" variant="light">After you send it, the Privacy Officer reviews the personal data first.</Alert>
      )}
      <Missing items={missing} />
      <Group>
        <Button disabled={missing.length > 0} loading={step.isPending}
          onClick={() => step.mutate({ save, action: "submit", ok: "Sent for review" })}>
          Save and send for review
        </Button>
        <Button variant="subtle" disabled={blocking.length > 0} loading={step.isPending}
          onClick={() => step.mutate({ save, ok: "Draft saved. You can finish it later." })}>
          Save and finish later
        </Button>
      </Group>
    </Stack>
  );
}

/** Read-only view for reviewers and everyone else. */
export function BuildSummary({ ticket }: { ticket: TicketDetail }) {
  const b = ticket.build;
  if (!b || !b.purpose) return <Text fz="sm" c="dimmed">The developer has not described the agent yet.</Text>;
  return (
    <KeyValues
      rows={[
        ["What it does / who uses it", b.purpose],
        ["AI models", b.models.map((m) => `${m.name} (runs in ${m.region})`).join(", ") || "—"],
        ["Tools it calls", b.tools.length ? b.tools.map((t) =>
          `${t.registry_entry ?? t.requested_tool_text} — ${t.access_mode === "user_oauth" ? "acts as the user" : "acts as the agent"}`).join("; ") : "None"],
        ["Other agents it calls", b.called_ticket_ids.length ? `${b.called_ticket_ids.length}` : "None"],
        ["Data it reads or writes", b.data_sources.map((d) => `${d.source_name} (${d.access_mode === "read" ? "reads" : "writes"})`).join("; ") || "None"],
        ["Cloud access it needs", b.permissions_requested],
        ["Personal data", b.personal_data_level ? PERSONAL_DATA_WORDS[b.personal_data_level] : "Not answered yet"],
        ["Special permissions asked", ticket.exceptions.length ? `${ticket.exceptions.length}` : "None"],
        ["Testing budget", b.requested_budget ?? "Default"],
        ["Production budget", b.production_budget ?? "Not set yet"],
        ["Design document", b.solution_doc?.filename ?? "—"],
      ]}
    />
  );
}
