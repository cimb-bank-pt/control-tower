import {
  AppShell,
  Badge,
  Button,
  Group,
  Indicator,
  SegmentedControl,
  Select,
  Text,
  UnstyledButton,
  useMantineColorScheme,
} from "@mantine/core";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { actAs, api, devUser, setActAs, setDevUser } from "../api";
import { tokens } from "../theme";
import type { Me } from "../types";
import { useMe } from "../ui";
import { ROLE_WORDS } from "../words";

function TopLink({ to, children }: { to: string; children: string }) {
  return (
    <NavLink
      to={to}
      end={to === "/"}
      style={({ isActive }) => ({
        color: isActive ? tokens.accent : tokens.ink2,
        textDecoration: "none",
        fontSize: 14,
        fontWeight: 500,
        borderBottom: isActive ? `2px solid ${tokens.accent}` : "2px solid transparent",
        paddingBottom: 4,
      })}
    >
      {children}
    </NavLink>
  );
}

/** Local demo only: act as one of the demo people. Shows each person's role. */
function ViewingAs() {
  const qc = useQueryClient();
  const users = useQuery({
    queryKey: ["demo-people"],
    queryFn: () =>
      api<{ email: string; display_name: string; roles: string[] }[]>("/api/v1/users"),
  });
  return (
    <Group gap={6} wrap="nowrap">
      <Badge color="warn" size="xs">Demo</Badge>
      <Text fz="xs" c="dimmed">Viewing as</Text>
      <Select
        size="xs"
        w={290}
        aria-label="Viewing as"
        data={(users.data ?? []).map((u) => ({
          value: u.email,
          label: u.roles.length ? `${u.display_name} — ${u.roles.map((r) => ROLE_WORDS[r] ?? r).join(", ")}` : u.display_name,
        }))}
        value={devUser()}
        onChange={(v) => {
          if (!v) return;
          setDevUser(v);
          qc.invalidateQueries();
        }}
        allowDeselect={false}
        searchable
      />
    </Group>
  );
}

/**
 * Cloud demo mode: the signed-in Admin acts as one of the seeded demo people
 * (@demo.local), so one person can walk the whole journey. Every change is
 * recorded under the demo person AND the real Admin (acted_by).
 */
function ActingAs({ me }: { me: Me }) {
  const qc = useQueryClient();
  const domain = me.act_as.domain ?? "";
  const people = useQuery({
    queryKey: ["demo-people", "act-as"],
    queryFn: () => api<{ email: string; display_name: string; roles: string[] }[]>("/api/v1/users"),
  });
  const real = me.act_as.real_user ?? me.user;
  const options = [
    { value: "", label: `Myself (${real.display_name})` },
    ...(people.data ?? [])
      .filter((u) => u.email.endsWith(`@${domain}`))
      .map((u) => ({
        value: u.email,
        label: u.roles.length ? `${u.display_name} — ${u.roles.map((r) => ROLE_WORDS[r] ?? r).join(", ")}` : u.display_name,
      })),
  ];
  return (
    <Group gap={6} wrap="nowrap">
      <Badge color="warn" size="xs">Demo mode</Badge>
      <Text fz="xs" c="dimmed">Acting as</Text>
      <Select size="xs" w={300} aria-label="Acting as" data={options} value={actAs()} searchable allowDeselect={false}
        onChange={(v) => { setActAs(v ?? ""); qc.invalidateQueries(); }} />
    </Group>
  );
}

function ActingBanner({ me }: { me: Me }) {
  const qc = useQueryClient();
  if (!me.act_as.real_user) return null;
  return (
    <div style={{ background: tokens.warn, color: "#fff", padding: "6px 24px", fontSize: 13, marginBottom: 16 }}>
      <Group justify="space-between" wrap="nowrap">
        <Text fz="sm" c="#fff">
          DEMO MODE: you ({me.act_as.real_user.display_name}) are acting as <b>{me.user.display_name}</b>.
          Every change is recorded under both names.
        </Text>
        <Button size="compact-xs" variant="white" color="dark"
          onClick={() => { setActAs(""); qc.invalidateQueries(); }}>
          Stop acting
        </Button>
      </Group>
    </div>
  );
}

export function Layout() {
  const me = useMe();
  const navigate = useNavigate();
  const { colorScheme, setColorScheme } = useMantineColorScheme();
  const unread = useQuery({
    queryKey: ["unread"],
    queryFn: () => api<{ unread: number }>("/api/v1/notifications/unread-count"),
    refetchInterval: 30_000,
  });
  const roles = me.data?.roles ?? [];
  const isAdmin = roles.includes("admin") || roles.includes("ai_governance");

  return (
    <AppShell header={{ height: 64 }} padding="lg">
      <AppShell.Header style={{ borderBottom: `1px solid ${tokens.rule}`, background: tokens.paper }}>
        <Group h="100%" px="lg" justify="space-between" wrap="nowrap">
          <Group gap="xl" wrap="nowrap">
            <UnstyledButton onClick={() => navigate("/")}>
              <Group gap={8} wrap="nowrap">
                <Text fw={600} style={{ letterSpacing: "-0.02em", color: tokens.ink }}>devx</Text>
                <Text c="dimmed" fz="sm">Control Tower</Text>
              </Group>
            </UnstyledButton>
            <Group gap="lg" wrap="nowrap">
              <TopLink to="/">Home</TopLink>
              <TopLink to="/tickets">All agents</TopLink>
              <Indicator disabled={!unread.data?.unread} label={unread.data?.unread} size={16} color="accent" offset={-2}>
                <TopLink to="/notifications">Inbox</TopLink>
              </Indicator>
              {isAdmin && <TopLink to="/admin">Admin</TopLink>}
            </Group>
          </Group>
          <Group gap="md" wrap="nowrap">
            {me.data?.act_as.available ? (
              <ActingAs me={me.data} />
            ) : me.data?.dev_auth ? (
              <ViewingAs />
            ) : (
              me.data && <Text fz="sm" c="dimmed">{me.data.user.display_name}</Text>
            )}
            <SegmentedControl
              size="xs"
              value={colorScheme === "light" ? "light" : "dark"}
              onChange={(v) => setColorScheme(v as "light" | "dark")}
              data={[{ value: "dark", label: "Dark" }, { value: "light", label: "Light" }]}
            />
          </Group>
        </Group>
      </AppShell.Header>
      <AppShell.Main style={{ background: tokens.paper }}>
        {me.data && <ActingBanner me={me.data} />}
        <div style={{ maxWidth: 1200, margin: "0 auto" }}>
          <Outlet />
        </div>
      </AppShell.Main>
    </AppShell>
  );
}
