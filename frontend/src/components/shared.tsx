import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type { TicketDetail } from "../types";
import { notifyError, notifyOk } from "../ui";

type SaveReq = { path: string; method?: string; body?: unknown; form?: FormData };

export type StepReq = {
  save?: SaveReq; // optional form save first
  action?: string; // then the step action
  data?: Record<string, unknown>;
  reason?: string | null;
  return_to?: string | null;
  ok?: string; // message on success
};

/**
 * One call for "save the form, then do the step". If the save works and the
 * step is refused, the saved draft is kept and the error explains why.
 */
export function useStep(ticket: TicketDetail) {
  const qc = useQueryClient();
  const key = ["ticket", ticket.ticket_id];
  return useMutation({
    mutationFn: async (req: StepReq) => {
      let result: TicketDetail | null = null;
      if (req.save) {
        result = await api<TicketDetail>(req.save.path, {
          method: req.save.method ?? "POST",
          body: req.save.body,
          form: req.save.form,
        });
      }
      if (req.action) {
        result = await api<TicketDetail>(`/api/v1/tickets/${ticket.ticket_id}/actions`, {
          method: "POST",
          body: {
            stage: ticket.current_stage,
            action: req.action,
            expected_stage: ticket.current_stage,
            reason: req.reason ?? null,
            return_to: req.return_to ?? null,
            data: req.data ?? {},
          },
        });
      }
      return result;
    },
    onSuccess: (t, req) => {
      if (t) qc.setQueryData(key, t);
      qc.invalidateQueries({ queryKey: ["tickets"] });
      qc.invalidateQueries({ queryKey: ["unread"] });
      qc.invalidateQueries({ queryKey: ["audit", ticket.ticket_id] });
      if (req.ok) notifyOk(req.ok);
    },
    onError: (err) => {
      qc.invalidateQueries({ queryKey: key });
      notifyError(err);
    },
  });
}

/** Simple save without a step action (drafts, assignments). */
export function useTicketMutation(ticketId: string, okMessage?: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (req: SaveReq) =>
      api<TicketDetail>(req.path, { method: req.method ?? "POST", body: req.body, form: req.form }),
    onSuccess: (t) => {
      qc.setQueryData(["ticket", ticketId], t);
      qc.invalidateQueries({ queryKey: ["tickets"] });
      qc.invalidateQueries({ queryKey: ["audit", ticketId] });
      if (okMessage) notifyOk(okMessage);
    },
    onError: notifyError,
  });
}
