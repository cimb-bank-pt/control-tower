import { Group, Stack, Text } from "@mantine/core";
import { tokens } from "../theme";
import type { EvalBrief, PipelineView, TicketDetail } from "../types";
import { Eyebrow, Mono } from "../ui";

type State = "done" | "bad" | "wait" | "idle";

/** Release states after which nothing more happens by itself. */
const FINISHED = new Set(["completed", "eval_failed", "deploy_failed", "sanity_failed", "superseded", "switch_failed"]);

/** True while the pipelines or Control Tower's jobs still work on this version (the page polls). */
export function pipelineActive(p: PipelineView | null): boolean {
  if (!p) return false;
  if (p.release) return !FINISHED.has(p.release.state);
  return p.commit_check?.decision === "allowed" && p.gate?.decision !== "blocked";
}

function Mark({ state }: { state: State }) {
  const color = state === "done" ? tokens.ok : state === "bad" ? tokens.warn : tokens.muted2;
  const sign = state === "done" ? "✓" : state === "bad" ? "✕" : state === "wait" ? "…" : "○";
  return <Text fz="sm" fw={600} lh={1.2} style={{ color }}>{sign}</Text>;
}

function Row({ n, title, state, detail }: { n: number; title: string; state: State; detail?: string | null }) {
  return (
    <Group wrap="nowrap" align="flex-start" gap="md" py={10} style={{ borderTop: `1px solid ${tokens.rule}` }}>
      <div style={{ width: 16, paddingTop: 2 }}><Mark state={state} /></div>
      <Stack gap={2} style={{ flex: 1, minWidth: 0 }}>
        <Text fz="sm" fw={500} c={state === "idle" ? "dimmed" : undefined}>{n}. {title}</Text>
        {detail && <Text fz="xs" c="dimmed" style={{ overflowWrap: "anywhere" }}>{detail}</Text>}
      </Stack>
    </Group>
  );
}

const pct = (v: number | null) => (v == null ? "—" : `${Math.round(v * 1000) / 10}%`);

export function evalSummary(e: EvalBrief): string {
  if (e.status === "running") return "The eval runner is sending the test cases to the agent…";
  if (e.decision === "error") return `The eval could not run: ${e.reason ?? "unknown error"}`;
  const base = `Pass rate ${pct(e.pass_rate)} (${e.passed}/${(e.passed ?? 0) + (e.failed ?? 0)}), needed ${pct(e.threshold)}.`;
  return e.decision === "passed" ? base : `${base} Below the threshold.`;
}

/** The deploy of the current version, step by step, from what the pipelines and jobs reported. */
export function PipelineRun({ ticket }: { ticket: TicketDetail }) {
  const p = ticket.pipeline;
  if (!p) return null;
  const prod = p.environment === "production";
  const where = prod ? "production" : "testing";
  const check = p.commit_check;
  const gate = p.gate;
  const rel = p.release;
  const ev = p.eval;

  const checkRow: [State, string] = !check
    ? ["idle", prod ? "Waits for the production tag on the approved version." : "Waits for the git tag on this version."]
    : check.decision === "allowed"
      ? ["done", prod ? "Allowed. Production reuses the image that passed testing (no new build)." : "Allowed. The build pipeline may build this version."]
      : ["bad", check.reason ?? "Blocked."];
  const imageRow: [State, string] = prod
    ? check?.image_digest ? ["done", `Same image as testing: ${check.image_digest.slice(0, 19)}…`] : ["idle", "Comes from the commit check."]
    : p.build ? ["done", `Image ${p.build.image_tag ?? ""} · ${p.build.image_digest.slice(0, 19)}…`]
    : check?.decision === "allowed" ? ["wait", "Building the container image…"] : ["idle", "Built only after the commit check allows it."];
  const gateRow: [State, string] = !gate
    ? ["idle", "After the Platform Engineer merges the image PR, the deploy pipeline reads the live IAM roles and asks."]
    : gate.decision === "allowed"
      ? ["done", `All ${gate.checks.length} checks passed: version, image, account, roles (project and resources), AI key.`]
      : ["bad", gate.reason ?? "Blocked."];
  const deployRow: [State, string] = !rel
    ? gate?.decision === "allowed" ? ["wait", "Deploying to Cloud Run…"] : ["idle", "Deploys only after the gate check allows it."]
    : rel.state === "deploy_failed" ? ["bad", "The deploy failed. Nothing changed for users."]
    : ["done", prod
        ? `New revision ${rel.revision ?? ""} at 0% traffic${rel.first_deploy ? " (first deploy: parking revision serves)" : ""}. Users stay on the current version.`
        : `Running at 100% in testing (${rel.revision ?? "revision"}).`];
  const evalRow: [State, string] = !p.checks_on.eval
    ? ["idle", "Turned off for now (Admin setting release_checks)."]
    : !ev
    ? rel && rel.state === "awaiting_eval" ? ["wait", rel.problem ?? "Control Tower starts the eval runner…"] : ["idle", "Runs the developer's test cases on the deployed agent."]
    : ev.status === "running" ? ["wait", evalSummary(ev)]
    : [ev.decision === "passed" ? "done" : "bad", evalSummary(ev)];

  const sanityFailed = p.sanity.some((s) => s.result === "failed");
  const sanityRow: [State, string] = !p.checks_on.sanity
    ? ["idle", "Turned off for now (Admin setting release_checks)."]
    : p.sanity.length
    ? [sanityFailed ? "bad" : "done", p.sanity.filter((s) => s.result !== "skipped")
        .map((s) => `${s.check.replaceAll("_", " ")}: ${s.result}`).join(" · ")]
    : rel?.state === "sanity_running" || rel?.state === "awaiting_sanity" ? ["wait", "Checking: no direct Vertex access, calls through LiteLLM, Model Armor, traces…"]
    : ["idle", "Runs after the eval passes."];
  const switchRow: [State, string] = rel?.state === "completed"
    ? ["done", "Traffic switched to the new version. The agent is live."]
    : rel?.state === "switch_failed" ? ["bad", rel.problem ?? "The traffic switch failed."]
    : rel?.state === "awaiting_switch" ? ["wait", "The deploy pipeline switches traffic now…"]
    : ["idle", "Only after every check passed."];

  return (
    <div style={{ border: `1px solid ${tokens.rule}`, padding: 16, background: tokens.paper }}>
      <Group justify="space-between" mb={6} wrap="nowrap">
        <Eyebrow accent>Pipelines · {where}</Eyebrow>
        <Text fz="xs" c="dimmed">Version <Mono>{p.commit_id.slice(0, 10)}</Mono></Text>
      </Group>
      <Row n={1} title="Commit check: may this version be built?" state={checkRow[0]} detail={checkRow[1]} />
      <Row n={2} title={prod ? "Image" : "Build the container image"} state={imageRow[0]} detail={imageRow[1]} />
      <Row n={3} title="Gate check: rules and IAM drift" state={gateRow[0]} detail={gateRow[1]} />
      <Row n={4} title={`Deploy to ${where}`} state={deployRow[0]} detail={deployRow[1]} />
      <Row n={5} title="Quality check (eval)" state={evalRow[0]} detail={evalRow[1]} />
      {prod && <Row n={6} title="Sanity checks" state={sanityRow[0]} detail={sanityRow[1]} />}
      {prod && <Row n={7} title="Switch traffic" state={switchRow[0]} detail={switchRow[1]} />}
    </div>
  );
}
