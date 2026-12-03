import { Accordion, Alert, Button, Group, NumberInput, Select, SimpleGrid, Stack, Switch, TagsInput, Text, TextInput } from "@mantine/core";
import { useState } from "react";
import type { EnvRecord, IamBinding, TicketDetail } from "../types";
import { fieldErrors } from "../api";
import { KeyValues, Missing, Mono, RequiredNote, fmt } from "../ui";
import { useStep } from "./shared";

const bindingText = (b: IamBinding) => `${b.role} on ${b.resource.replace(/^\/\//, "")}`;

const RUNTIMES = [
  { value: "cloud_run", label: "Cloud Run" },
  { value: "agent_runtime", label: "Agent Runtime" },
  { value: "gke", label: "GKE" },
];

export function EnvSummary({ env }: { env: EnvRecord }) {
  return (
    <KeyValues
      rows={[
        ["Runs on", RUNTIMES.find((r) => r.value === env.runtime)?.label ?? env.runtime],
        ["Cloud project", <Mono>{env.gcp_project}</Mono>],
        ["Agent's account", <Mono>{env.service_account_email}</Mono>],
        ["Permissions of that account", env.iam_roles.length ? env.iam_roles.map((r) => <div key={r}><Mono>{r}</Mono></div>) : "None"],
        ["Permissions on single resources", env.iam_bindings.length
          ? env.iam_bindings.map((b) => <div key={bindingText(b)}><Mono>{bindingText(b)}</Mono></div>) : "None"],
        ["AI key (name in Secret Manager)", <Mono>{env.litellm_key_secret_name}</Mono>],
        ["AI key label", <Mono>{env.litellm_key_alias}</Mono>],
        ["Budget", env.budget ?? "Default"],
        ["Recorded by", `${env.recorded_by?.display_name ?? "—"} on ${fmt(env.recorded_at)}`],
        ["Step done", env.confirmed_at ? `${env.confirmed_by?.display_name ?? "—"} on ${fmt(env.confirmed_at)}` : "Not yet — the gate refuses deploys until then"],
      ]}
    />
  );
}

/** Steps 8 and 12: the Platform Engineer records the setup; one button saves and marks ready. */
export function EnvForm({ ticket, environment }: { ticket: TicketDetail; environment: "staging" | "production" }) {
  const cur = ticket.environments[environment] ?? ticket.environments.staging;
  const prod = environment === "production";
  const [f, setF] = useState({
    runtime: cur?.runtime ?? "cloud_run",
    gcp_project: cur?.gcp_project ?? "",
    service_account_email: cur?.service_account_email ?? "",
    iam_roles: cur?.iam_roles ?? [],
    invoker_grants: cur?.invoker_grants ?? [],
    litellm_key_secret_name: cur?.litellm_key_secret_name ?? "",
    litellm_key_alias: cur?.litellm_key_alias ?? "",
    budget: (ticket.environments[environment]?.budget ?? "") as number | string,
    credentials_secret_name: cur?.credentials_secret_name ?? "",
    guardrail_names: cur?.guardrail_names ?? [],
    cmek_key_name: cur?.cmek_key_name ?? "",
    vpc_egress_setting: cur?.vpc_egress_setting ?? "all-traffic",
    in_vpcsc_perimeter: cur?.in_vpcsc_perimeter ?? false,
    config_repo_folder: cur?.config_repo_folder ?? "",
    agent_identifier: ticket.agent_identifier ?? "",
    agent_registry_entry: ticket.agent_registry_entry ?? "",
    iam_bindings: cur?.iam_bindings ?? [],
  });
  const proposal = ticket.terraform_proposals[environment];
  const [proposalId, setProposalId] = useState<string | null>(null);
  const fromTerraform = proposalId !== null;
  const useTerraform = () => {
    if (!proposal) return;
    const r = proposal.record;
    setF({ ...f, runtime: r.runtime, gcp_project: r.gcp_project, service_account_email: r.service_account_email,
      iam_roles: r.iam_roles, iam_bindings: r.iam_bindings, litellm_key_secret_name: r.litellm_key_secret_name,
      litellm_key_alias: r.litellm_key_alias, budget: r.budget ?? f.budget,
      config_repo_folder: r.config_repo_folder ?? f.config_repo_folder });
    setProposalId(proposal.proposal_id);
  };
  const set = (k: string, v: unknown) => setF({ ...f, [k]: v });
  const step = useStep(ticket);
  const save = {
    path: `/api/v1/tickets/${ticket.ticket_id}/environments/${environment}`, method: "PUT",
    body: {
      ...f, budget: f.budget === "" ? null : f.budget,
      credentials_secret_name: f.credentials_secret_name || null, cmek_key_name: f.cmek_key_name || null,
      config_repo_folder: f.config_repo_folder || null,
      agent_identifier: prod ? f.agent_identifier : null,
      agent_registry_entry: prod ? f.agent_registry_entry || null : null,
      proposal_id: proposalId,
    },
  };

  const errs = fieldErrors(step.error);
  const missing = [
    ...(prod && !f.agent_identifier.trim() ? ["The agent name"] : []),
    ...(f.runtime ? [] : ["Where it runs"]),
    ...(f.gcp_project.trim() ? [] : ["The cloud project"]),
    ...(f.service_account_email.trim().length >= 3 ? [] : ["The agent's account"]),
    ...(f.litellm_key_secret_name.trim() ? [] : ["The AI key name in Secret Manager"]),
    ...(f.litellm_key_alias.trim() ? [] : ["The AI key label in LiteLLM"]),
  ];

  return (
    <Stack>
      {proposal && !fromTerraform && (
        <Alert color="accent" variant="light" title="terraform apply sent the values for this step">
          <Stack gap="xs">
            <Text fz="sm">
              Run <Mono>{proposal.terraform.run_id ?? "—"}</Mono> on {fmt(proposal.proposed_at)}. Use them so that
              nothing is typed by hand.
            </Text>
            <Group><Button size="xs" onClick={useTerraform}>Use Terraform values</Button></Group>
          </Stack>
        </Alert>
      )}
      <Text fz="sm" c="dimmed">
        {fromTerraform
          ? "These values come from terraform apply and cannot be changed here. Check them, then save."
          : "Every deploy is checked against this record: the pipeline reads the account's real roles in Google Cloud. Never paste a key itself — only its name."}
      </Text>
      <RequiredNote />
      <SimpleGrid cols={{ base: 1, sm: 2 }}>
        {prod && <TextInput label="Agent name used in traces and the registry" withAsterisk value={f.agent_identifier}
          error={errs.agent_identifier}
          onChange={(e) => set("agent_identifier", e.currentTarget.value)} placeholder="aix-agent-financial-advisor" />}
        {prod && <TextInput label="Agent Registry entry (optional)" value={f.agent_registry_entry}
          onChange={(e) => set("agent_registry_entry", e.currentTarget.value)} />}
        <Select label="Runs on" withAsterisk data={RUNTIMES} value={f.runtime} error={errs.runtime}
          onChange={(v) => set("runtime", v)} allowDeselect={false} />
        <TextInput label="Cloud project" withAsterisk value={f.gcp_project} readOnly={fromTerraform} error={errs.gcp_project}
          placeholder="for example devx-cimb-ct-poc" onChange={(e) => set("gcp_project", e.currentTarget.value)} />
        <TextInput label="Agent's account (service account email)" withAsterisk value={f.service_account_email} readOnly={fromTerraform}
          error={errs.service_account_email} placeholder="name@project.iam.gserviceaccount.com"
          onChange={(e) => set("service_account_email", e.currentTarget.value)} />
        <TagsInput label="Permissions of that account (optional)" description="Project IAM roles. Press Enter after each one."
          value={f.iam_roles} onChange={(v) => set("iam_roles", v)} readOnly={fromTerraform} />
        <TextInput label="AI key: name in Secret Manager" withAsterisk value={f.litellm_key_secret_name} readOnly={fromTerraform}
          error={errs.litellm_key_secret_name} onChange={(e) => set("litellm_key_secret_name", e.currentTarget.value)} />
        <TextInput label="AI key: label in LiteLLM" withAsterisk value={f.litellm_key_alias} readOnly={fromTerraform}
          error={errs.litellm_key_alias} onChange={(e) => set("litellm_key_alias", e.currentTarget.value)} />
        <NumberInput label="Budget (optional)" error={errs.budget}
          description={prod ? "Empty = the budget the Tech Lead approved." : "Empty = the budget the developer asked for."}
          min={0} value={f.budget} onChange={(v) => set("budget", v)} />
      </SimpleGrid>
      {f.iam_bindings.length > 0 && (
        <Stack gap={2}>
          <Text fz="sm" fw={500}>Permissions on single resources</Text>
          {f.iam_bindings.map((b) => <Mono key={bindingText(b)}>{bindingText(b)}</Mono>)}
        </Stack>
      )}
      <Accordion variant="contained" chevronPosition="left">
        <Accordion.Item value="more">
          <Accordion.Control><Text fz="sm">More settings (all optional)</Text></Accordion.Control>
          <Accordion.Panel>
            <SimpleGrid cols={{ base: 1, sm: 2 }}>
              <TagsInput label="Who may call the agent" value={f.invoker_grants} onChange={(v) => set("invoker_grants", v)} />
              <TagsInput label="Safety filters" value={f.guardrail_names} onChange={(v) => set("guardrail_names", v)} />
              <TextInput label="Other credentials (secret name)" value={f.credentials_secret_name} onChange={(e) => set("credentials_secret_name", e.currentTarget.value)} />
              <TextInput label="Encryption key (CMEK)" value={f.cmek_key_name} onChange={(e) => set("cmek_key_name", e.currentTarget.value)} />
              <TextInput label="Network egress setting" value={f.vpc_egress_setting} onChange={(e) => set("vpc_egress_setting", e.currentTarget.value)} />
              <TextInput label="Folder in the config repository" value={f.config_repo_folder} onChange={(e) => set("config_repo_folder", e.currentTarget.value)} />
              <Switch label="Project is inside the bank's network fence (VPC-SC)" mt="lg" checked={f.in_vpcsc_perimeter}
                onChange={(e) => set("in_vpcsc_perimeter", e.currentTarget.checked)} />
            </SimpleGrid>
          </Accordion.Panel>
        </Accordion.Item>
      </Accordion>
      <Missing items={missing} verb="To save it" />
      <Group>
        <Button disabled={missing.length > 0} loading={step.isPending}
          onClick={() => step.mutate({ save, action: "complete",
            ok: prod ? "Production ready. The deploy pipeline can deploy now." : "Testing set up. The developer can now send a version." })}>
          {prod ? "Save and mark production ready" : "Save and mark testing ready"}
        </Button>
        <Button variant="subtle" disabled={missing.length > 0} loading={step.isPending}
          onClick={() => step.mutate({ save, ok: "Draft saved. You can finish it later." })}>
          Save and finish later
        </Button>
      </Group>
    </Stack>
  );
}
