import { useState } from "react";
import * as Collapsible from "@radix-ui/react-collapsible";
import * as Tabs from "@radix-ui/react-tabs";
import { useLocation, useNavigate, useParams } from "react-router-dom";
import {
  AlertOctagon,
  ChevronDown,
  FileDiff,
  GitBranch,
  GitCommitHorizontal,
  GitFork,
  GitPullRequest,
  MessageSquarePlus,
  OctagonX,
  ScrollText,
  Send,
  Wrench,
} from "lucide-react";
import { DecisionCard } from "../components/DecisionCard";
import { WorkflowGraph } from "../components/WorkflowGraph";
import { useOrchestrator } from "../state/OrchestratorContext";

export function RunDetailView() {
  const { runId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const {
    runs,
    decisions,
    stopRun,
    addReviewComment,
    routeFindingToImplementer,
  } = useOrchestrator();

  const run = runs.find((r) => r.id === runId) ?? runs[0];
  const [selectedStageId, setSelectedStageId] = useState<string | null>(null);
  const [commentLine, setCommentLine] = useState<number>(82);
  const [commentText, setCommentText] = useState("");

  if (!run) {
    return (
      <div className="panel" style={{ flex: 1, padding: 24 }}>
        <div className="mono muted">Run not found.</div>
      </div>
    );
  }

  const activeTab = location.pathname.endsWith("/review")
    ? "review"
    : location.pathname.endsWith("/transcript")
      ? "transcript"
      : "graph";

  const handleTabChange = (next: string) => {
    if (next === "review") navigate(`/runs/${run.id}/review`);
    else if (next === "transcript") navigate(`/runs/${run.id}/transcript`);
    else navigate(`/runs/${run.id}`);
  };

  const activeStage =
    run.stages.find((s) => s.id === selectedStageId) ??
    run.stages.find((s) => s.status === "running") ??
    run.stages.find((s) => s.status === "waiting") ??
    run.stages.find((s) => s.status === "failed") ??
    run.stages[0];

  const runDecisions = decisions.filter((d) => d.runId === run.id && !d.resolved);
  const isActive = run.overallStatus === "running" || run.overallStatus === "waiting";
  const blockingCount = run.findings.filter((f) => f.severity === "blocking").length;

  return (
    <div className="panel" style={{ flex: 1 }}>
      {/* Run Telemetry Header */}
      <div className="panel-header" style={{ flexWrap: "wrap" }}>
        <div className="col" style={{ gap: 3, minWidth: 0 }}>
          <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
            <span className="mono" style={{ color: "var(--state-running)", fontWeight: 700 }}>
              {run.repo}#{run.ticketNumber}
            </span>
            <span className="badge idle">Size {run.size}</span>
            <span className="badge idle">{run.ticketStatus}</span>
            <span className={`badge ${run.overallStatus === "stopped" ? "failed" : run.overallStatus}`}>
              {run.overallStatus === "running" && <span className="state-dot pulse" />}
              {run.overallStatus}
            </span>
          </div>
          <div style={{ fontWeight: 600, fontSize: 15.5 }}>{run.ticketTitle}</div>
        </div>

        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          {run.branch && (
            <span className="sha-pill">
              <GitBranch size={11} /> {run.branch}
            </span>
          )}
          {run.pullRequest && (
            <span className="badge running">
              <GitPullRequest size={11} /> PR #{run.pullRequest}
            </span>
          )}
          {run.headSha && (
            <span className="sha-pill">
              <GitCommitHorizontal size={11} /> {run.headSha}
            </span>
          )}
          <button
            type="button"
            className="btn stop sm"
            disabled={!isActive}
            onClick={() => stopRun(run.id)}
          >
            <OctagonX size={12} /> Stop Run
          </button>
        </div>
      </div>

      {/* Radix Tabs synced to real URLs */}
      <Tabs.Root
        value={activeTab}
        onValueChange={handleTabChange}
        style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}
      >
        <div
          className="between"
          style={{
            padding: "6px 14px",
            borderBottom: "1px solid var(--border-subtle)",
            background: "var(--bg-elevated)",
          }}
        >
          <Tabs.List className="tabs-list" aria-label="Run inspection views">
            <Tabs.Trigger className="tabs-trigger" value="graph">
              <GitFork size={12} /> Live Workflow Graph
            </Tabs.Trigger>
            <Tabs.Trigger className="tabs-trigger" value="review">
              <FileDiff size={12} /> Review Workspace
              {blockingCount > 0 && <span className="badge failed">{blockingCount} blocking</span>}
            </Tabs.Trigger>
            <Tabs.Trigger className="tabs-trigger" value="transcript">
              <ScrollText size={12} /> Session Transcripts ({run.transcripts.length})
            </Tabs.Trigger>
          </Tabs.List>

          {run.worktree && (
            <span
              className="mono muted truncate"
              style={{ fontSize: 10.5, minWidth: 0, maxWidth: 260 }}
              title={`worktree: ${run.worktree}`}
            >
              worktree: {run.worktree}
            </span>
          )}
        </div>

        {/* TAB 1: LIVE WORKFLOW GRAPH (VIEW 2) */}
        <Tabs.Content
          value="graph"
          className="panel-body col"
          style={{ gap: 12, display: activeTab === "graph" ? "flex" : "none" }}
        >
          <WorkflowGraph
            stages={run.stages}
            selectedStageId={activeStage?.id ?? null}
            onSelectStage={setSelectedStageId}
          />

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
            {/* Selected Stage Detail */}
            {activeStage && (
              <div className="card col" style={{ gap: 8 }}>
                <div className="between">
                  <span style={{ fontSize: 13.5, fontWeight: 600 }}>
                    Stage: {activeStage.label}
                  </span>
                  <span className={`badge ${activeStage.status === "pending" ? "idle" : activeStage.status}`}>
                    {activeStage.status}
                  </span>
                </div>
                <div className="secondary" style={{ fontSize: 13.5 }}>{activeStage.currentStep}</div>
                <div className="row mono muted" style={{ fontSize: 12, flexWrap: "wrap", gap: 14 }}>
                  <span>role: {activeStage.role ?? "engine"}</span>
                  <span>duration: {activeStage.durationSec}s</span>
                  {activeStage.tokensIn !== undefined && (
                    <span>
                      tokens: {activeStage.tokensIn.toLocaleString()} in /{" "}
                      {(activeStage.tokensOut ?? 0).toLocaleString()} out
                    </span>
                  )}
                </div>
              </div>
            )}

            {/* Open Decisions for this Run */}
            <div className="col" style={{ gap: 8 }}>
              {runDecisions.length === 0 ? (
                <div className="card mono muted" style={{ fontSize: 11.5 }}>
                  No pending decisions blocking this run.
                </div>
              ) : (
                runDecisions.map((d) => <DecisionCard key={d.id} item={d} compact />)
              )}
            </div>
          </div>
        </Tabs.Content>

        {/* TAB 2: REVIEW WORKSPACE (VIEW 6) */}
        <Tabs.Content
          value="review"
          className="panel-body col"
          style={{ gap: 12, display: activeTab === "review" ? "flex" : "none" }}
        >
          {/* Structured Findings */}
          <div className="col" style={{ gap: 8 }}>
            <div className="muted" style={{ fontSize: 12, fontWeight: 600 }}>
              Review Findings ({run.findings.length})
            </div>
            {run.findings.length === 0 ? (
              <div className="card mono muted" style={{ fontSize: 12 }}>
                No findings recorded for this run yet.
              </div>
            ) : (
              run.findings.map((f) => (
                <div
                  key={f.id}
                  className="card col"
                  style={{
                    gap: 6,
                    borderLeft: `3px solid ${f.severity === "blocking" ? "var(--state-failed)" : "var(--state-running)"}`,
                  }}
                >
                  <div className="between" style={{ flexWrap: "wrap" }}>
                    <div className="row" style={{ gap: 8 }}>
                      <span className={`badge ${f.severity === "blocking" ? "failed" : "running"}`}>
                        <AlertOctagon size={11} />
                        {f.severity === "blocking" ? "Blocking finding" : "Non-blocking finding"}
                      </span>
                      <span className="mono" style={{ fontSize: 11.5, color: "var(--state-running)" }}>
                        {f.file}:{f.line}
                      </span>
                    </div>
                    {f.status === "sent_to_implementer" ? (
                      <span className="badge waiting">Routed to implementer</span>
                    ) : (
                      <button
                        type="button"
                        className="btn primary sm"
                        onClick={() => routeFindingToImplementer(run.id, f.id)}
                      >
                        <Send size={11} /> Route to implementer
                      </button>
                    )}
                  </div>
                  <div className="mono muted" style={{ fontSize: 11 }}>
                    Scenario: {f.scenario}
                  </div>
                  <div style={{ fontSize: 12.5 }}>{f.explanation}</div>
                  <div className="secondary" style={{ fontSize: 11.5 }}>
                    <strong>Trigger:</strong> {f.trigger} · <strong>Fix:</strong> {f.suggestedFix}
                  </div>
                </div>
              ))
            )}
          </div>

          {/* Diff View + Inline Comments returning to implementer */}
          <div className="card col" style={{ gap: 8, padding: 0, overflow: "hidden" }}>
            <div
              className="between mono"
              style={{
                padding: "8px 12px",
                borderBottom: "1px solid var(--border-subtle)",
                fontSize: 11.5,
              }}
            >
              <span>{run.diffFile}</span>
              <span className="muted">Click any line number to target inline comment</span>
            </div>
            <table className="diff-table">
              <tbody>
                {run.diffLines.map((ln, idx) => {
                  const targetLine = ln.newLine ?? ln.oldLine ?? idx + 1;
                  const lineComments = run.inlineComments.filter((c) => c.line === targetLine);
                  return (
                    <tr
                      key={idx}
                      className={
                        ln.kind === "add"
                          ? "diff-line-add"
                          : ln.kind === "del"
                            ? "diff-line-del"
                            : ""
                      }
                    >
                      <td
                        className="diff-ln"
                        style={{ cursor: "pointer" }}
                        onClick={() => setCommentLine(targetLine)}
                      >
                        {ln.oldLine ?? ""}
                      </td>
                      <td
                        className="diff-ln"
                        style={{
                          cursor: "pointer",
                          color: commentLine === targetLine ? "var(--state-running)" : undefined,
                        }}
                        onClick={() => setCommentLine(targetLine)}
                      >
                        {ln.newLine ?? ""}
                      </td>
                      <td className="diff-code">
                        <div>
                          {ln.kind === "add" ? "+ " : ln.kind === "del" ? "- " : "  "}
                          {ln.text}
                        </div>
                        {lineComments.map((c) => (
                          <div
                            key={c.id}
                            className="card"
                            style={{
                              marginTop: 6,
                              marginBottom: 4,
                              borderLeft: "3px solid var(--state-waiting)",
                              fontFamily: "var(--font-sans)",
                              fontSize: 12,
                            }}
                          >
                            <div className="between mono muted" style={{ fontSize: 10 }}>
                              <span>
                                {c.author} · {c.routedToImplementer ? "returned to implementer" : "note"}
                              </span>
                              <span>{c.createdAt}</span>
                            </div>
                            <div style={{ marginTop: 3 }}>{c.body}</div>
                          </div>
                        ))}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>

            <div
              className="row"
              style={{
                padding: "10px 12px",
                borderTop: "1px solid var(--border-subtle)",
                background: "var(--bg-surface)",
              }}
            >
              <span className="sha-pill">Line {commentLine}</span>
              <input
                className="field-input"
                placeholder={`Add inline review comment on ${run.diffFile}:${commentLine} (routes back to implementer)…`}
                value={commentText}
                onChange={(e) => setCommentText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && commentText.trim()) {
                    addReviewComment(run.id, run.diffFile, commentLine, commentText);
                    setCommentText("");
                  }
                }}
              />
              <button
                type="button"
                className="btn primary sm"
                disabled={!commentText.trim()}
                onClick={() => {
                  addReviewComment(run.id, run.diffFile, commentLine, commentText);
                  setCommentText("");
                }}
              >
                <MessageSquarePlus size={12} /> Send to Implementer
              </button>
            </div>
          </div>
        </Tabs.Content>

        {/* TAB 3: FOLDABLE SESSION TRANSCRIPTS (VIEW 7 — FINAL RESULT ON TOP) */}
        <Tabs.Content
          value="transcript"
          className="panel-body col"
          style={{ gap: 12, display: activeTab === "transcript" ? "flex" : "none" }}
        >
          {run.transcripts.length === 0 ? (
            <div className="card mono muted">No session transcripts recorded yet.</div>
          ) : (
            run.transcripts.map((tr) => (
              <div key={tr.id} className="card col" style={{ gap: 10 }}>
                <div className="between">
                  <div className="row" style={{ gap: 8 }}>
                    <span className="badge running">{tr.role}</span>
                    <span className="mono muted" style={{ fontSize: 11 }}>
                      stage: {tr.stage}
                    </span>
                  </div>
                  <span className="mono muted" style={{ fontSize: 11 }}>
                    {tr.elapsedSec}s · {tr.tokensIn.toLocaleString()} in /{" "}
                    {tr.tokensOut.toLocaleString()} out
                  </span>
                </div>

                {/* Final result pinned at top */}
                <div
                  className="card"
                  style={{
                    background: "var(--bg-surface)",
                    borderLeft: "3px solid var(--state-done)",
                  }}
                >
                  <div className="mono" style={{ fontSize: 11.5, fontWeight: 600, color: "var(--state-done)", marginBottom: 4 }}>
                    Final result
                  </div>
                  <div style={{ fontWeight: 600, fontSize: 14, marginBottom: 4 }}>{tr.finalResultTitle}</div>
                  <div className="secondary" style={{ fontSize: 13 }}>
                    {tr.finalResultMarkdown}
                  </div>
                </div>

                {/* Collapsed tool calls via Radix Collapsible */}
                <div className="col" style={{ gap: 6 }}>
                  <div className="muted" style={{ fontSize: 12, fontWeight: 500 }}>
                    Tool calls ({tr.toolCalls.length} — collapsed by default)
                  </div>
                  {tr.toolCalls.map((tc) => (
                    <Collapsible.Root key={tc.id} className="rx-collapsible">
                      <Collapsible.Trigger className="rx-collapsible-trigger">
                        <span className="row truncate" style={{ flex: 1, minWidth: 0 }}>
                          <Wrench size={12} style={{ color: "var(--state-running)", flexShrink: 0 }} />
                          <span style={{ color: "var(--state-running)" }}>{tc.tool}</span>
                          <span className="secondary truncate">{tc.summary}</span>
                        </span>
                        <span className="row muted" style={{ flexShrink: 0 }}>
                          <span>{tc.durationMs}ms</span>
                          <ChevronDown size={13} />
                        </span>
                      </Collapsible.Trigger>
                      <Collapsible.Content className="rx-collapsible-content col">
                        <div>
                          <span className="muted">INPUT: </span>
                          {tc.input}
                        </div>
                        <div>
                          <span className="muted">OUTPUT: </span>
                          {tc.output}
                        </div>
                      </Collapsible.Content>
                    </Collapsible.Root>
                  ))}
                </div>
              </div>
            ))
          )}
        </Tabs.Content>
      </Tabs.Root>
    </div>
  );
}
