import { Button, Group, Loader, SimpleGrid, Stack, Text, Title } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { TicketTable } from "../components/TicketTable";
import { RiskBadge } from "../components/RiskTab";
import { tokens } from "../theme";
import type { TicketSummary } from "../types";
import { useMe } from "../ui";
import { ROLE_WORDS, STEP } from "../words";

function WorkCard({ t }: { t: TicketSummary }) {
  const navigate = useNavigate();
  const step = t.current_stage ? STEP[t.current_stage] : null;
  return (
    <div
      style={{ border: `1px solid ${tokens.accent}`, borderLeft: `3px solid ${tokens.accent}`, padding: 16, background: tokens.paper2 }}
    >
      <Stack gap={6}>
        <Group justify="space-between" wrap="nowrap">
          <Text fw={500}>{t.title}</Text>
          <RiskBadge tier={t.risk_tier} />
        </Group>
        <Text fz="sm">Your step: <b>{step?.title}</b></Text>
        <Text fz="sm" c="dimmed">{step?.you}</Text>
        <Group mt={4}>
          <Button size="sm" onClick={() => navigate(`/tickets/${t.ticket_id}`)}>Open</Button>
        </Group>
      </Stack>
    </div>
  );
}

export function MyWork() {
  const me = useMe();
  const navigate = useNavigate();
  const actionable = useQuery({
    queryKey: ["tickets", "actionable"],
    queryFn: () => api<TicketSummary[]>("/api/v1/tickets?scope=actionable"),
  });
  const mine = useQuery({
    queryKey: ["tickets", "mine"],
    queryFn: () => api<TicketSummary[]>("/api/v1/tickets?scope=mine"),
  });
  const roles = me.data?.roles ?? [];
  const work = actionable.data ?? [];

  return (
    <Stack gap="xl">
      <Group justify="space-between" align="flex-end">
        <Stack gap={4}>
          <Title order={2} style={{ letterSpacing: "-0.02em", fontWeight: 500 }}>
            Hi {me.data?.user.display_name?.split(" ")[0] ?? ""}
          </Title>
          <Text c="dimmed">
            {roles.length
              ? `You are: ${roles.map((r) => ROLE_WORDS[r] ?? r).join(", ")}.`
              : "You have no role yet. Ask an Admin to give you one."}
            {!!me.data?.pending_roles.length &&
              ` Waiting for a second approval: ${me.data.pending_roles.map((r) => ROLE_WORDS[r] ?? r).join(", ")}.`}
          </Text>
        </Stack>
        {roles.includes("idea_owner") && (
          <Button onClick={() => navigate("/tickets/new")}>Start a new agent idea</Button>
        )}
      </Group>

      <Stack gap="sm">
        <Text fw={500} fz="lg">
          {work.length ? `${work.length} agent${work.length > 1 ? "s" : ""} waiting for you` : "Nothing is waiting for you"}
        </Text>
        {actionable.isLoading ? (
          <Loader size="sm" />
        ) : work.length ? (
          <SimpleGrid cols={{ base: 1, md: 2 }}>
            {work.map((t) => <WorkCard key={t.ticket_id} t={t} />)}
          </SimpleGrid>
        ) : (
          <Text fz="sm" c="dimmed">When an agent needs your step, it appears here and in your inbox.</Text>
        )}
      </Stack>

      <Stack gap="sm">
        <Text fw={500} fz="lg">Agents you own or work on</Text>
        {mine.isLoading ? <Loader size="sm" /> : <TicketTable rows={mine.data ?? []} empty="None yet." />}
      </Stack>
    </Stack>
  );
}
