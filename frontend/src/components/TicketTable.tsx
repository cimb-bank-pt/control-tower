import { Anchor, Badge, Table, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { tokens } from "../theme";
import type { TicketSummary } from "../types";
import { PHASES, ROLE_WORDS, STATUS_WORDS, STEP, phaseOf } from "../words";
import { RiskBadge } from "./RiskTab";

const STATUS_COLOR: Record<string, string> = { live: "ok", rejected: "warn", in_review: "accent", idea: "ink" };

export function TicketTable({ rows, empty }: { rows: TicketSummary[]; empty: string }) {
  if (!rows.length) {
    return <Text c="dimmed" fz="sm" py="md">{empty}</Text>;
  }
  return (
    <Table highlightOnHover verticalSpacing="sm">
      <Table.Thead>
        <Table.Tr>
          <Table.Th>Agent</Table.Th>
          <Table.Th>Status</Table.Th>
          <Table.Th>Where it is</Table.Th>
          <Table.Th>Waiting for</Table.Th>
          <Table.Th>Risk</Table.Th>
        </Table.Tr>
      </Table.Thead>
      <Table.Tbody>
        {rows.map((t) => {
          const phase = PHASES[phaseOf(t.current_stage)];
          return (
            <Table.Tr key={t.ticket_id}>
              <Table.Td>
                <Anchor component={Link} to={`/tickets/${t.ticket_id}`} fw={500} style={{ color: tokens.ink }}>
                  {t.title}
                </Anchor>
                <Text fz="xs" c="dimmed">Owner {t.owner?.display_name}</Text>
              </Table.Td>
              <Table.Td><Badge color={STATUS_COLOR[t.status] ?? "ink"}>{STATUS_WORDS[t.status] ?? t.status}</Badge></Table.Td>
              <Table.Td fz="sm">
                {t.current_stage ? (
                  <>
                    {phase?.name}
                    <Text fz="xs" c="dimmed">{STEP[t.current_stage]?.title}</Text>
                  </>
                ) : t.status === "live" ? "Finished" : "—"}
              </Table.Td>
              <Table.Td fz="sm">
                {t.can_act ? (
                  <Text fz="sm" fw={600} style={{ color: tokens.accent }}>You</Text>
                ) : t.waiting_for_role ? ROLE_WORDS[t.waiting_for_role] : "—"}
              </Table.Td>
              <Table.Td><RiskBadge tier={t.risk_tier} /></Table.Td>
            </Table.Tr>
          );
        })}
      </Table.Tbody>
    </Table>
  );
}
