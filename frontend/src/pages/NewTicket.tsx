import { Button, Group, Select, Stack, Text, TextInput, Textarea } from "@mantine/core";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, fieldErrors } from "../api";
import type { TicketDetail } from "../types";
import { Emph, Missing, PageTitle, RequiredNote, notifyError, useReference } from "../ui";

export function NewTicket() {
  const ref = useReference();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [bu, setBu] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () =>
      api<TicketDetail>("/api/v1/tickets", {
        method: "POST",
        body: { title, description, business_unit_id: bu },
      }),
    onSuccess: (t) => {
      qc.invalidateQueries({ queryKey: ["tickets"] });
      navigate(`/tickets/${t.ticket_id}`);
    },
    onError: notifyError,
  });

  const errs = fieldErrors(create.error);
  const missing = [
    ...(title.trim().length >= 3 ? [] : ["An agent name (3 characters or more)"]),
    ...(bu ? [] : ["A business unit"]),
  ];

  return (
    <div style={{ maxWidth: 720 }}>
      <PageTitle eyebrow="New agent">
        Raise a new <Emph>agent idea</Emph>
      </PageTitle>
      <Text c="dimmed" fz="sm" mb="lg">
        Describe the idea. On the next page you can still edit it, then send it for approval.
      </Text>
      <Stack>
        <RequiredNote />
        <TextInput
          label="Agent name"
          value={title}
          onChange={(e) => setTitle(e.currentTarget.value)}
          withAsterisk
          error={errs.title}
        />
        <Textarea
          label="What should it do, and why? (optional now)"
          description="You must fill this in before you send the idea for approval."
          minRows={5}
          autosize
          value={description}
          onChange={(e) => setDescription(e.currentTarget.value)}
          error={errs.description}
        />
        <Select
          label="Business unit"
          description="Includes the Sharia business unit"
          data={(ref.data?.business_units ?? []).map((b) => ({
            value: b.business_unit_id,
            label: b.is_sharia ? `${b.name} (Sharia)` : b.name,
          }))}
          value={bu}
          onChange={setBu}
          withAsterisk
          error={errs.business_unit_id}
        />
        <Missing items={missing} verb="To create it" />
        <Group>
          <Button
            onClick={() => create.mutate()}
            loading={create.isPending}
            disabled={missing.length > 0}
          >
            Create the ticket
          </Button>
        </Group>
      </Stack>
    </div>
  );
}
