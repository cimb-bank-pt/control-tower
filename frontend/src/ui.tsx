import { Badge, Group, Stack, Table, Text, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { api, errorText } from "./api";
import { tierColor, tokens } from "./theme";
import type { Me, Reference } from "./types";
import { RISK_WORDS, STATUS_WORDS } from "./words";

export function useMe() {
  return useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/api/v1/me") });
}

export function useReference() {
  return useQuery({
    queryKey: ["reference"],
    queryFn: () => api<Reference>("/api/v1/reference"),
    staleTime: 60_000,
  });
}

export function useRoleLabel() {
  const ref = useReference();
  return (code: string | null | undefined) =>
    ref.data?.roles.find((r) => r.code === code)?.label ?? code ?? "";
}

export function notifyError(err: unknown) {
  notifications.show({ color: "warn", title: "Not done", message: errorText(err) });
}

export function notifyOk(message: string) {
  notifications.show({ color: "ok", title: "Done", message });
}

export function Eyebrow({ children, accent }: { children: ReactNode; accent?: boolean }) {
  return (
    <Text
      ff="monospace"
      fz={11}
      tt="uppercase"
      style={{ letterSpacing: "0.14em", color: accent ? tokens.accent : tokens.muted }}
    >
      {children}
    </Text>
  );
}

export function PageTitle({
  eyebrow,
  children,
  right,
}: {
  eyebrow: string;
  children: ReactNode;
  right?: ReactNode;
}) {
  return (
    <Group justify="space-between" align="flex-end" mb="lg">
      <Stack gap={4}>
        <Eyebrow>{eyebrow}</Eyebrow>
        <Title order={2} style={{ letterSpacing: "-0.02em", fontWeight: 500 }}>
          {children}
        </Title>
      </Stack>
      {right}
    </Group>
  );
}

export function Emph({ children }: { children: ReactNode }) {
  return (
    <span
      style={{
        fontFamily: "'Source Serif 4', Georgia, serif",
        fontStyle: "italic",
        color: tokens.accent,
        fontWeight: 400,
      }}
    >
      {children}
    </span>
  );
}

export function Section({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Stack gap="xs" mb="lg">
      <div style={{ borderBottom: `1px solid ${tokens.ink}`, paddingBottom: 4 }}>
        <Eyebrow>{label}</Eyebrow>
      </div>
      {children}
    </Stack>
  );
}

export function KeyValues({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <Table withRowBorders horizontalSpacing="sm" verticalSpacing={6}>
      <Table.Tbody>
        {rows.map(([k, v]) => (
          <Table.Tr key={k}>
            <Table.Td w={220} c="dimmed" fz="sm">
              {k}
            </Table.Td>
            <Table.Td fz="sm">{v ?? "—"}</Table.Td>
          </Table.Tr>
        ))}
      </Table.Tbody>
    </Table>
  );
}

export function TierBadge({ tier }: { tier: string | null }) {
  if (!tier) return <Badge color="ink">Risk not set yet</Badge>;
  return <Badge color={tierColor[tier] ?? "ink"}>{RISK_WORDS[tier] ?? tier}</Badge>;
}

const STATUS_COLOR: Record<string, string> = {
  idea: "ink",
  in_review: "accent",
  live: "ok",
  rejected: "warn",
  decommissioned: "ink",
};

export function StatusBadge({ status }: { status: string }) {
  return <Badge color={STATUS_COLOR[status] ?? "ink"}>{STATUS_WORDS[status] ?? status}</Badge>;
}

export function fmt(value: string | null | undefined): string {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime())
    ? value
    : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function Mono({ children }: { children: ReactNode }) {
  return (
    <Text span ff="monospace" fz="xs">
      {children}
    </Text>
  );
}

/** The list of what is still missing, shown next to a send button. */
export function Missing({ items, verb = "To send it" }: { items: string[]; verb?: string }) {
  if (!items.length) return null;
  return (
    <Stack gap={2}>
      <Text fz="sm" fw={500} style={{ color: tokens.warn }}>
        {verb}, you still need:
      </Text>
      {items.map((i) => (
        <Text key={i} fz="sm" style={{ color: tokens.warn }}>
          • {i}
        </Text>
      ))}
    </Stack>
  );
}

export function RequiredNote() {
  return (
    <Text fz="xs" c="dimmed">
      <Text span c="warn">*</Text> = required. Everything else is optional.
    </Text>
  );
}

export function FieldError({ message }: { message?: string }) {
  if (!message) return null;
  return (
    <Text fz="sm" style={{ color: tokens.warn }}>
      {message}
    </Text>
  );
}
