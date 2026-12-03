import { Group, Stack, Text } from "@mantine/core";
import { tokens } from "../theme";
import type { TicketDetail } from "../types";
import { PHASES, STEP, phaseOf } from "../words";

/** Five plain phases instead of fifteen numbered stages. */
export function Progress({ ticket }: { ticket: TicketDetail }) {
  const live = ticket.status === "live" && !ticket.current_stage; // a new version shows its progress
  const rejected = ticket.status === "rejected";
  const current = live ? PHASES.length : phaseOf(ticket.current_stage);
  return (
    <Stack gap={6}>
      <Group gap={0} wrap="nowrap" align="stretch">
        {PHASES.map((p, i) => {
          const done = live || i < current;
          const now = !live && !rejected && i === current;
          const color = done ? tokens.ok : now ? tokens.accent : tokens.muted2;
          return (
            <Stack key={p.name} gap={6} style={{ flex: 1 }}>
              <div style={{ height: 4, background: done || now ? color : tokens.rule, marginRight: 4 }} />
              <Text fz="sm" fw={now ? 600 : 400} style={{ color: now ? tokens.accent : done ? tokens.ink2 : tokens.muted2 }}>
                {p.name}
              </Text>
              <Text fz={11} style={{ color }}>
                {done ? "Done" : now ? "Now" : ""}
              </Text>
            </Stack>
          );
        })}
      </Group>
      {ticket.current_stage && !rejected && (
        <Text fz="sm" c="dimmed">
          Current step: <b>{STEP[ticket.current_stage]?.title}</b>
        </Text>
      )}
    </Stack>
  );
}
