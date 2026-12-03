import { Loader, SegmentedControl } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { TicketTable } from "../components/TicketTable";
import type { TicketSummary } from "../types";
import { PageTitle } from "../ui";

export function TicketsPage() {
  const [filter, setFilter] = useState("all");
  const tickets = useQuery({
    queryKey: ["tickets", "all"],
    queryFn: () => api<TicketSummary[]>("/api/v1/tickets?scope=all"),
  });
  const rows = (tickets.data ?? []).filter((t) => filter === "all" || t.status === filter);
  return (
    <>
      <PageTitle
        eyebrow="All agents"
        right={
          <SegmentedControl
            size="xs"
            value={filter}
            onChange={setFilter}
            data={[
              { value: "all", label: "All" },
              { value: "idea", label: "Idea" },
              { value: "in_review", label: "In review" },
              { value: "live", label: "Live" },
              { value: "rejected", label: "Rejected" },
            ]}
          />
        }
      >
        Every agent, one ticket each
      </PageTitle>
      {tickets.isLoading ? <Loader size="sm" /> : <TicketTable rows={rows} empty="No tickets." />}
    </>
  );
}
