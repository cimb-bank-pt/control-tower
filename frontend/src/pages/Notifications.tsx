import { Anchor, Badge, Button, Group, Loader, Table, Text } from "@mantine/core";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api";
import { tokens } from "../theme";
import type { Notification } from "../types";
import { EVENT_WORDS } from "../words";
import { PageTitle, fmt, notifyError } from "../ui";

export function NotificationsPage() {
  const qc = useQueryClient();
  const list = useQuery({
    queryKey: ["notifications"],
    queryFn: () => api<Notification[]>("/api/v1/notifications"),
  });
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["notifications"] });
    qc.invalidateQueries({ queryKey: ["unread"] });
  };
  const readAll = useMutation({
    mutationFn: () => api("/api/v1/notifications/read-all", { method: "POST" }),
    onSuccess: refresh,
    onError: notifyError,
  });
  const readOne = useMutation({
    mutationFn: (id: string) => api(`/api/v1/notifications/${id}/read`, { method: "POST" }),
    onSuccess: refresh,
  });

  return (
    <>
      <PageTitle
        eyebrow="Inbox"
        right={
          <Button variant="outline" onClick={() => readAll.mutate()} loading={readAll.isPending}>
            Mark all as read
          </Button>
        }
      >
        Your messages
      </PageTitle>
      {list.isLoading ? (
        <Loader size="sm" />
      ) : !list.data?.length ? (
        <Text c="dimmed">No notifications.</Text>
      ) : (
        <Table verticalSpacing="sm">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>When</Table.Th>
              <Table.Th>Event</Table.Th>
              <Table.Th>Message</Table.Th>
              <Table.Th />
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {list.data.map((n) => (
              <Table.Tr key={n.notification_id} style={{ opacity: n.read_at ? 0.55 : 1 }}>
                <Table.Td fz="sm" c="dimmed" w={180}>
                  {fmt(n.sent_at)}
                </Table.Td>
                <Table.Td w={190}>
                  <Badge color={n.priority === "urgent" || n.event === "deploy_blocked" || n.event === "sanity_check_failed" ? "warn" : n.event === "stage_assigned" ? "accent" : "ink"}>
                    {EVENT_WORDS[n.event] ?? n.event}
                  </Badge>
                </Table.Td>
                <Table.Td fz="sm">
                  {n.ticket_id ? (
                    <Anchor
                      component={Link}
                      to={`/tickets/${n.ticket_id}`}
                      style={{ color: tokens.ink }}
                      onClick={() => !n.read_at && readOne.mutate(n.notification_id)}
                    >
                      {n.message}
                    </Anchor>
                  ) : (
                    n.message
                  )}
                </Table.Td>
                <Table.Td w={120}>
                  {!n.read_at && (
                    <Group justify="flex-end">
                      <Button size="compact-xs" variant="subtle"
                        onClick={() => readOne.mutate(n.notification_id)}>
                        Mark read
                      </Button>
                    </Group>
                  )}
                </Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      )}
    </>
  );
}
