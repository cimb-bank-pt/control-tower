import {
  Alert,
  Badge,
  Button,
  Checkbox,
  Group,
  JsonInput,
  Loader,
  Select,
  Stack,
  Table,
  Tabs,
  Text,
  TextInput,
} from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import type { AdminUser, SignInOverview } from "../types";
import { PageTitle, Section, notifyError, notifyOk, useMe, useReference, useRoleLabel } from "../ui";

/** Sign-in access: the Admin's decision, checked against IAP when IAP is managed here. */
function SignInCell({ u, self, canEdit, onChange }: {
  u: AdminUser; self: boolean; canEdit: boolean; onChange: (allowed: boolean) => void;
}) {
  const { allowed, in_iap } = u.sign_in;
  const mismatch = in_iap !== null && in_iap !== allowed;
  return (
    <Stack gap={4}>
      <Group gap={6} wrap="nowrap">
        <Badge color={allowed ? "ok" : "ink"}>{allowed ? "Can sign in" : "No sign-in"}</Badge>
        {canEdit && u.status === "active" && !(self && allowed) && (
          <Button size="compact-xs" variant="subtle" color={allowed ? "warn" : "accent"}
            onClick={() => onChange(!allowed)}>
            {allowed ? "Remove sign-in" : "Allow sign-in"}
          </Button>
        )}
      </Group>
      {mismatch && (
        <Group gap={6} wrap="nowrap">
          <Text fz="xs" c="warn">IAP says {in_iap ? "allowed" : "not allowed"}</Text>
          {canEdit && !self && (
            <Button size="compact-xs" variant="subtle" onClick={() => onChange(allowed)}>Fix</Button>
          )}
        </Group>
      )}
    </Stack>
  );
}

function UsersPanel() {
  const qc = useQueryClient();
  const me = useMe();
  const ref = useReference();
  const roleLabel = useRoleLabel();
  const users = useQuery({ queryKey: ["admin-users"], queryFn: () => api<AdminUser[]>("/api/v1/admin/users") });
  const access = useQuery({
    queryKey: ["admin-sign-in"],
    queryFn: () => api<SignInOverview>("/api/v1/admin/sign-in-access"),
  });
  const [allowSignIn, setAllowSignIn] = useState(true);
  const [grant, setGrant] = useState<Record<string, string | null>>({});
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["admin-users"] });
    qc.invalidateQueries({ queryKey: ["admin-sign-in"] });
  };
  const call = useMutation({
    mutationFn: (r: { path: string; method: string; body?: unknown }) => api(r.path, { method: r.method, body: r.body }),
    onSuccess: () => { refresh(); qc.invalidateQueries({ queryKey: ["me"] }); notifyOk("Saved"); },
    onError: notifyError,
  });
  const isAdmin = me.data?.roles.includes("admin");
  const downloadReport = async () => {
    try {
      const csv = await api<string>("/api/v1/admin/access-report");
      const url = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = "control-tower-access.csv";
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      notifyError(e);
    }
  };

  if (users.isLoading) return <Loader size="sm" />;
  return (
    <>
      <Text fz="sm" c="dimmed" mb="xs">
        Two things decide what a person can do. <b>Sign-in</b>: may they open Control Tower at all (IAP).{" "}
        <b>Roles</b>: what they may do inside it. Admin, AI Governance and Tech Lead need a second sign-off
        from another Admin or AI Governance. Nobody changes their own roles or removes their own sign-in.
        Turning an account off also removes its sign-in.
      </Text>
      {access.data && (
        <Alert mb="md" variant="light" color={access.data.error ? "warn" : access.data.managed ? "accent" : "ink"}>
          {access.data.error
            ? `Could not read the sign-in list from IAP: ${access.data.error}`
            : access.data.managed
              ? "Sign-in changes here are applied to IAP for this site straight away."
              : "Local mode: sign-in decisions are recorded here but not applied to IAP."}
          {access.data.outside_members.length > 0 && (
            <Text fz="sm" mt={6}>
              Also allowed by IAP, but with no account here: {access.data.outside_members.join(", ")}
            </Text>
          )}
        </Alert>
      )}
      <Table verticalSpacing="sm">
        <Table.Thead>
          <Table.Tr>
            <Table.Th>Person</Table.Th>
            <Table.Th>Roles</Table.Th>
            <Table.Th>Grant a role</Table.Th>
            <Table.Th>Sign-in</Table.Th>
            <Table.Th>Account</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {(users.data ?? []).map((u) => (
            <Table.Tr key={u.user_id}>
              <Table.Td>
                <Text fz="sm" fw={500}>{u.display_name}</Text>
                <Text fz="xs" c="dimmed">{u.email}</Text>
              </Table.Td>
              <Table.Td>
                <Group gap={6}>
                  {u.roles.map((r) => (
                    <Group key={r.user_role_id} gap={2} wrap="nowrap">
                      <Badge color={r.approved ? "ink" : "warn"}>
                        {roleLabel(r.role)}{r.approved ? "" : " · pending"}
                      </Badge>
                      {!r.approved && (
                        <Button size="compact-xs" variant="subtle"
                          onClick={() => call.mutate({ path: `/api/v1/admin/user-roles/${r.user_role_id}/sign-off`, method: "POST" })}>
                          Sign off
                        </Button>
                      )}
                      {isAdmin && u.user_id !== me.data?.user.user_id && (
                        <Button size="compact-xs" variant="subtle" color="warn"
                          onClick={() => call.mutate({ path: `/api/v1/admin/users/${u.user_id}/roles/${r.role}`, method: "DELETE" })}>
                          Remove
                        </Button>
                      )}
                    </Group>
                  ))}
                </Group>
              </Table.Td>
              <Table.Td w={260}>
                {isAdmin && (
                  <Group gap={6} wrap="nowrap">
                    <Select size="xs" placeholder="Role" value={grant[u.user_id] ?? null}
                      data={(ref.data?.roles ?? []).map((r) => ({ value: r.code, label: r.label }))}
                      onChange={(v) => setGrant({ ...grant, [u.user_id]: v })} />
                    <Button size="xs" variant="outline" disabled={!grant[u.user_id]}
                      onClick={() => call.mutate({ path: `/api/v1/admin/users/${u.user_id}/roles`, method: "POST", body: { role: grant[u.user_id] } })}>
                      Grant
                    </Button>
                  </Group>
                )}
              </Table.Td>
              <Table.Td>
                <SignInCell u={u} self={u.user_id === me.data?.user.user_id} canEdit={!!isAdmin}
                  onChange={(allowed) => call.mutate({ path: `/api/v1/admin/users/${u.user_id}/sign-in`, method: "PUT", body: { allowed } })} />
              </Table.Td>
              <Table.Td>
                <Group gap={6}>
                  <Badge color={u.status === "active" ? "ok" : "warn"}>{u.status === "active" ? "On" : "Off"}</Badge>
                  {isAdmin && u.user_id !== me.data?.user.user_id && (
                    <Button size="compact-xs" variant="subtle"
                      onClick={() => call.mutate({ path: `/api/v1/admin/users/${u.user_id}`, method: "PATCH",
                        body: { status: u.status === "active" ? "disabled" : "active" } })}>
                      {u.status === "active" ? "Turn off" : "Turn on"}
                    </Button>
                  )}
                </Group>
              </Table.Td>
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
      {isAdmin && (
        <Section label="Add a person">
          <Group align="flex-end">
            <TextInput label="Email" withAsterisk value={email} onChange={(e) => setEmail(e.currentTarget.value)} />
            <TextInput label="Name" withAsterisk value={name} onChange={(e) => setName(e.currentTarget.value)} />
            <Checkbox mb={8} label="Let them sign in now" checked={allowSignIn}
              onChange={(e) => setAllowSignIn(e.currentTarget.checked)} />
            <Button variant="outline" disabled={!email || !name}
              onClick={() => call.mutate({ path: "/api/v1/admin/users", method: "POST",
                body: { email, display_name: name, allow_sign_in: allowSignIn } })}>
              Add the person
            </Button>
            <Button variant="subtle" onClick={downloadReport}>
              Download the access report (CSV)
            </Button>
          </Group>
        </Section>
      )}
    </>
  );
}

function SettingsPanel() {
  const qc = useQueryClient();
  const me = useMe();
  const settings = useQuery({
    queryKey: ["admin-settings"],
    queryFn: () => api<{ key: string; value: unknown; editor_role: string }[]>("/api/v1/admin/settings"),
  });
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: (r: { key: string; value: unknown }) =>
      api(`/api/v1/admin/settings/${r.key}`, { method: "PUT", body: { value: r.value } }),
    onSuccess: () => { qc.invalidateQueries(); notifyOk("Setting saved (audit-logged)"); },
    onError: notifyError,
  });
  const roleLabel = useRoleLabel();
  if (settings.isLoading) return <Loader size="sm" />;
  return (
    <Stack>
      {(settings.data ?? []).map((s) => {
        const canEdit = me.data?.roles.includes(s.editor_role);
        const text = drafts[s.key] ?? JSON.stringify(s.value, null, 2);
        return (
          <Section key={s.key} label={`${s.key} · edited by ${roleLabel(s.editor_role)}`}>
            <JsonInput value={text} autosize minRows={2} maxRows={18} readOnly={!canEdit} formatOnBlur
              onChange={(v) => setDrafts({ ...drafts, [s.key]: v })} validationError="Not valid JSON" />
            {canEdit && (
              <Group>
                <Button size="xs" variant="outline" onClick={() => {
                  try { save.mutate({ key: s.key, value: JSON.parse(text) }); } catch (e) { notifyError(e); }
                }}>
                  Save {s.key}
                </Button>
              </Group>
            )}
          </Section>
        );
      })}
    </Stack>
  );
}

export function Admin() {
  return (
    <>
      <PageTitle eyebrow="Admin">People, roles and settings</PageTitle>
      <Tabs defaultValue="users">
        <Tabs.List mb="md">
          <Tabs.Tab value="users">People and roles</Tabs.Tab>
          <Tabs.Tab value="settings">Settings</Tabs.Tab>
        </Tabs.List>
        <Tabs.Panel value="users"><UsersPanel /></Tabs.Panel>
        <Tabs.Panel value="settings"><SettingsPanel /></Tabs.Panel>
      </Tabs>
    </>
  );
}
