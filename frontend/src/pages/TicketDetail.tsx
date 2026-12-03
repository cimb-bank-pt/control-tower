import { Accordion, Anchor, Badge, Group, Loader, Stack, Text, Title } from "@mantine/core";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link, useParams } from "react-router-dom";
import { api, errorText } from "../api";
import { BuildSummary } from "../components/BuildTab";
import { EnvSummary } from "../components/EnvironmentsTab";
import { NextStep } from "../components/NextStep";
import { pipelineActive } from "../components/Pipeline";
import { AboutAgent, Decisions, People } from "../components/OverviewTab";
import { Progress } from "../components/Progress";
import { DeployChecks, ExceptionsList, History } from "../components/RecordTabs";
import { RiskBadge, RiskSummary } from "../components/RiskTab";
import type { TicketDetail } from "../types";
import { notifyOk } from "../ui";
import { STATUS_WORDS } from "../words";

const STATUS_COLOR: Record<string, string> = { live: "ok", rejected: "warn", in_review: "accent", idea: "ink" };

export function TicketDetailPage() {
  const { ticketId = "" } = useParams();
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["ticket", ticketId],
    queryFn: () => api<TicketDetail>(`/api/v1/tickets/${ticketId}`),
    // While the pipelines or jobs work on this version, follow them.
    refetchInterval: (query) => (pipelineActive(query.state.data?.pipeline ?? null) ? 3000 : false),
  });
  const stage = q.data?.current_stage;
  const status = q.data?.status;
  const prev = useRef<{ stage?: string | null; status?: string }>({});
  useEffect(() => {
    const p = prev.current;
    if (p.stage === "9" && stage === "10") notifyOk("Deployed to testing. The Quality Owner checks the agent next.");
    if (p.stage === "12" && status === "live") notifyOk("Deployed to production. The agent is live.");
    if (p.stage !== undefined && p.stage !== stage) {
      qc.invalidateQueries({ queryKey: ["tickets"] });
      qc.invalidateQueries({ queryKey: ["unread"] });
    }
    prev.current = { stage, status };
  }, [stage, status, qc]);
  if (q.isLoading) return <Loader />;
  if (q.error || !q.data) return <Text c="warn">{errorText(q.error)}</Text>;
  const t = q.data;
  const envs = Object.entries(t.environments);

  return (
    <Stack gap="xl" maw={920} mx="auto">
      <Stack gap={6}>
        <Anchor component={Link} to="/tickets" fz="sm" c="dimmed">← All agents</Anchor>
        <Group justify="space-between" align="flex-start" wrap="nowrap">
          <Title order={2} style={{ letterSpacing: "-0.02em", fontWeight: 500 }}>{t.title}</Title>
          <Group gap="xs" wrap="nowrap">
            <Badge color={STATUS_COLOR[t.status] ?? "ink"}>{STATUS_WORDS[t.status] ?? t.status}</Badge>
            <RiskBadge tier={t.risk_tier} />
          </Group>
        </Group>
        <Text fz="sm" c="dimmed">
          Owner {t.owner?.display_name} · {t.business_unit?.name}
        </Text>
      </Stack>

      <Progress ticket={t} />

      <NextStep ticket={t} />

      <Accordion multiple variant="separated" chevronPosition="left" defaultValue={[]}>
        <Accordion.Item value="about">
          <Accordion.Control>About this agent</Accordion.Control>
          <Accordion.Panel><AboutAgent ticket={t} /></Accordion.Panel>
        </Accordion.Item>
        <Accordion.Item value="risk">
          <Accordion.Control>Risk level</Accordion.Control>
          <Accordion.Panel><RiskSummary ticket={t} /></Accordion.Panel>
        </Accordion.Item>
        <Accordion.Item value="build">
          <Accordion.Control>How it is built</Accordion.Control>
          <Accordion.Panel><BuildSummary ticket={t} /></Accordion.Panel>
        </Accordion.Item>
        {t.exceptions.length > 0 && (
          <Accordion.Item value="exceptions">
            <Accordion.Control>Special permissions ({t.exceptions.length})</Accordion.Control>
            <Accordion.Panel><ExceptionsList ticket={t} /></Accordion.Panel>
          </Accordion.Item>
        )}
        <Accordion.Item value="setup">
          <Accordion.Control>Cloud setup {envs.length ? `(${envs.length})` : ""}</Accordion.Control>
          <Accordion.Panel>
            {!envs.length && <Text fz="sm" c="dimmed">Not set up yet.</Text>}
            {envs.map(([name, env]) => (
              <Stack key={name} gap={4} mb="md">
                <Text fw={500}>{name === "staging" ? "Testing" : "Production"}</Text>
                <EnvSummary env={env} />
              </Stack>
            ))}
          </Accordion.Panel>
        </Accordion.Item>
        <Accordion.Item value="decisions">
          <Accordion.Control>Decisions so far ({t.approvals.length})</Accordion.Control>
          <Accordion.Panel><Decisions ticket={t} /></Accordion.Panel>
        </Accordion.Item>
        <Accordion.Item value="deploy">
          <Accordion.Control>Deploy checks ({t.gate_requests.length})</Accordion.Control>
          <Accordion.Panel><DeployChecks ticket={t} /></Accordion.Panel>
        </Accordion.Item>
        <Accordion.Item value="people">
          <Accordion.Control>People on this ticket</Accordion.Control>
          <Accordion.Panel><People ticket={t} /></Accordion.Panel>
        </Accordion.Item>
        <Accordion.Item value="history">
          <Accordion.Control>Full history</Accordion.Control>
          <Accordion.Panel><History ticket={t} /></Accordion.Panel>
        </Accordion.Item>
      </Accordion>
    </Stack>
  );
}
