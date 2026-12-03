import { Alert, Badge, Button, Group, Radio, Stack, Text } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "../api";
import type { Questionnaire, RiskPreview, TicketDetail } from "../types";
import { KeyValues, Missing } from "../ui";
import { RISK_WORDS } from "../words";
import { useStep } from "./shared";

function applicable(q: Questionnaire, answers: Record<string, string>) {
  const q0 = q.questions.find((x) => x.question_number === q.ai_type_question);
  const label = q0?.options.find((o) => o.option_id === answers[q0?.question_id ?? ""])?.label;
  const aiType = label ? q.ai_types[label] : null;
  return q.questions.filter(
    (x) =>
      x.question_number === q.ai_type_question ||
      (aiType && (x.ai_type === null || x.ai_type === aiType)),
  );
}

export function RiskBadge({ tier }: { tier: string | null | undefined }) {
  if (!tier) return <Badge color="ink">Risk not set yet</Badge>;
  const color = tier === "tier_2" ? "warn" : tier === "tier_1" ? "accent" : "ok";
  return <Badge color={color}>{RISK_WORDS[tier] ?? tier}</Badge>;
}

/** Step 3: the owner answers the questions; one button saves and calculates. */
export function QuestionnaireForm({ ticket }: { ticket: TicketDetail }) {
  const qn = useQuery({
    queryKey: ["questionnaire"],
    queryFn: () => api<Questionnaire>("/api/v1/questionnaire"),
  });
  const [answers, setAnswers] = useState<Record<string, string>>(ticket.risk?.answers ?? {});
  const step = useStep(ticket);

  const questions = useMemo(() => (qn.data ? applicable(qn.data, answers) : []), [qn.data, answers]);
  const optionIds = questions.map((q) => answers[q.question_id]).filter(Boolean);
  const complete = questions.length > 1 && optionIds.length === questions.length;
  const preview = useQuery({
    queryKey: ["risk-preview", optionIds.join(",")],
    queryFn: () =>
      api<RiskPreview>("/api/v1/risk/preview", { method: "POST", body: { option_ids: optionIds } }),
    enabled: complete,
  });

  const choose = (questionId: string, optionId: string) => {
    const next = { ...answers, [questionId]: optionId };
    if (qn.data) {
      const keep = new Set(applicable(qn.data, next).map((q) => q.question_id));
      for (const k of Object.keys(next)) if (!keep.has(k)) delete next[k];
    }
    setAnswers(next);
  };
  const save = { path: `/api/v1/tickets/${ticket.ticket_id}/risk-answers`, method: "PUT",
    body: { option_ids: optionIds } };

  const unanswered = questions
    .map((q, i) => ({ q, i }))
    .filter(({ q }) => !answers[q.question_id])
    .map(({ i }) => (i === 0 ? "the kind of AI" : `question ${i}`));
  const missing = questions.length <= 1 ? ["The kind of AI (the other questions then appear)"]
    : unanswered.length ? [`An answer to ${unanswered.join(", ")}`] : [];

  return (
    <Stack gap="lg">
      <Text fz="xs" c="dimmed">Every question needs an answer.</Text>
      {questions.map((q, i) => (
        <Radio.Group
          key={q.question_id}
          label={
            <Text fw={500}>
              {i === 0 ? "What kind of AI is it?" : `${i}. ${q.question_text}`}
              <Text span c="warn"> *</Text>
            </Text>
          }
          value={answers[q.question_id] ?? null}
          onChange={(v) => choose(q.question_id, v)}
        >
          <Stack gap={6} mt={6}>
            {q.options.map((o) => (
              <Radio
                key={o.option_id}
                value={o.option_id}
                label={
                  <Text fz="sm">
                    {o.option_text}
                    {o.is_tier2_trigger && (
                      <Text span c="warn" fz="xs" ml={6}>
                        makes it High risk
                      </Text>
                    )}
                  </Text>
                }
              />
            ))}
          </Stack>
        </Radio.Group>
      ))}
      {questions.length <= 1 && (
        <Text fz="sm" c="dimmed">Choose the kind of AI first. The other questions then appear.</Text>
      )}
      {complete && preview.data && (
        <Alert color="accent" variant="light">
          <Group gap="sm">
            <Text fz="sm">Result if you submit now:</Text>
            <RiskBadge tier={preview.data.computed_tier} />
            {preview.data.triggers_fired.length > 0 && (
              <Text fz="sm" c="dimmed">because of {preview.data.triggers_fired.length} high-risk answer(s)</Text>
            )}
          </Group>
        </Alert>
      )}
      <Missing items={missing} verb="To calculate the risk" />
      <Group>
        <Button
          disabled={!complete}
          loading={step.isPending}
          onClick={() => step.mutate({ save, action: "submit", ok: "Risk level calculated and sent to AI Governance" })}
        >
          Calculate risk and send
        </Button>
        <Button variant="subtle" loading={step.isPending}
          onClick={() => step.mutate({ save, ok: "Answers saved" })}>
          Save and finish later
        </Button>
      </Group>
      <Text fz="xs" c="dimmed">
        The wording of the last three questions is a draft until AI Governance sends the official template.
      </Text>
    </Stack>
  );
}

/** Read-only result for everyone. */
export function RiskSummary({ ticket }: { ticket: TicketDetail }) {
  const r = ticket.risk;
  if (!r?.computed_tier) return <Text fz="sm" c="dimmed">The risk questions are not answered yet.</Text>;
  return (
    <KeyValues
      rows={[
        ["Calculated from the answers", <RiskBadge tier={r.computed_tier} />],
        ["Confirmed by AI Governance", r.final_tier ? <RiskBadge tier={r.final_tier} /> : "Not yet"],
        ["Why", r.triggers_fired.length
          ? `High-risk answer to question(s) ${r.triggers_fired.map((t) => t.split("=")[0].slice(1)).join(", ")}`
          : `Business score ${r.business_score}, technical score ${r.tech_score} (out of 100)`],
        ["Reason for changing the level", r.override_reason ?? "—"],
      ]}
    />
  );
}
