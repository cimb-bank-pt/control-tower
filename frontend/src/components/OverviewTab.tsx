import { Select, Table, Text } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api";
import type { TicketDetail } from "../types";
import { KeyValues, Mono, fmt, useMe } from "../ui";
import { ROLE_WORDS, STEP } from "../words";
import { useTicketMutation } from "./shared";

export function AboutAgent({ ticket }: { ticket: TicketDetail }) {
  return (
    <KeyValues
      rows={[
        ["Idea", <Text fz="sm" style={{ whiteSpace: "pre-wrap" }}>{ticket.description || "—"}</Text>],
        ["Business unit", ticket.business_unit ? `${ticket.business_unit.name}` : "—"],
        ["Idea Owner", ticket.owner?.display_name],
        ["Developer", ticket.assignments.developer?.display_name ?? "Not chosen yet"],
        ["Code repository", ticket.source_repo ? <Mono>{ticket.source_repo}</Mono> : "Set at the architecture review"],
        ["Agent name in production", ticket.agent_identifier ? <Mono>{ticket.agent_identifier}</Mono> : "Set at production setup"],
        ["Ticket number", ticket.ref],
        ["Raised on", fmt(ticket.created_at)],
      ]}
    />
  );
}

const DECISION_WORDS: Record<string, string> = {
  approved: "Approved",
  returned: "Sent back",
  rejected: "Rejected",
};

export function Decisions({ ticket }: { ticket: TicketDetail }) {
  if (!ticket.approvals.length) return <Text fz="sm" c="dimmed">No decisions yet.</Text>;
  return (
    <Table>
      <Table.Tbody>
        {ticket.approvals.map((a, i) => (
          <Table.Tr key={i}>
            <Table.Td fz="xs" c="dimmed" w={160}>{fmt(a.decided_at)}</Table.Td>
            <Table.Td fz="sm" w={220}>{STEP[a.stage]?.title ?? a.stage}</Table.Td>
            <Table.Td fz="sm" w={110} c={a.decision === "approved" ? "ok" : "warn"}>{DECISION_WORDS[a.decision]}</Table.Td>
            <Table.Td fz="sm">
              {a.approver?.display_name}
              {a.reason && <Text span c="dimmed" fz="sm"> — “{a.reason}”</Text>}
            </Table.Td>
          </Table.Tr>
        ))}
      </Table.Tbody>
    </Table>
  );
}

const ASSIGNABLE = [
  "idea_approver", "ai_governance", "dpo", "senior_architect", "platform_engineer",
  "quality_owner", "security_architect", "tech_lead",
];

function AssignRow({ ticket, role }: { ticket: TicketDetail; role: string }) {
  const users = useQuery({
    queryKey: ["users", role],
    queryFn: () => api<{ user_id: string; display_name: string }[]>(`/api/v1/users?role=${role}`),
  });
  const m = useTicketMutation(ticket.ticket_id, "Saved");
  return (
    <Table.Tr>
      <Table.Td fz="sm" w={240}>{ROLE_WORDS[role]}</Table.Td>
      <Table.Td>
        <Select size="xs" clearable placeholder="Anyone with this role"
          data={(users.data ?? []).map((u) => ({ value: u.user_id, label: u.display_name }))}
          value={ticket.assignments[role]?.user_id ?? null}
          onChange={(v) => m.mutate({ path: `/api/v1/tickets/${ticket.ticket_id}/assignments/${role}`, method: "PUT", body: { user_id: v } })} />
      </Table.Td>
    </Table.Tr>
  );
}

export function People({ ticket }: { ticket: TicketDetail }) {
  const me = useMe();
  const isAdmin = me.data?.roles.includes("admin");
  return (
    <>
      <Text fz="sm" c="dimmed" mb="xs">
        {isAdmin
          ? "Name a person for a step if only they should do it. Empty means anyone with the role."
          : "If no person is named, anyone with the role can do the step. Admins can name people."}
      </Text>
      <Table>
        <Table.Tbody>
          <Table.Tr><Table.Td fz="sm" w={240}>Idea Owner</Table.Td><Table.Td fz="sm">{ticket.owner?.display_name}</Table.Td></Table.Tr>
          <Table.Tr><Table.Td fz="sm">Developer</Table.Td><Table.Td fz="sm">{ticket.assignments.developer?.display_name ?? "Not chosen yet"}</Table.Td></Table.Tr>
          {isAdmin
            ? ASSIGNABLE.map((r) => <AssignRow key={r} ticket={ticket} role={r} />)
            : ASSIGNABLE.filter((r) => ticket.assignments[r]).map((r) => (
                <Table.Tr key={r}><Table.Td fz="sm">{ROLE_WORDS[r]}</Table.Td><Table.Td fz="sm">{ticket.assignments[r]?.display_name}</Table.Td></Table.Tr>
              ))}
        </Table.Tbody>
      </Table>
    </>
  );
}
