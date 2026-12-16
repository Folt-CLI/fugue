import { useEffect, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Link, useSearchParams } from "react-router-dom";
import {
  ArrowRight,
  CheckCircle2,
  ExternalLink,
  GitCommitHorizontal,
  GitPullRequest,
  HelpCircle,
  Layers,
  OctagonX,
  Send,
  ShieldAlert,
  X,
} from "lucide-react";
import type { InboxDecision } from "../types/orchestrator";
import { useOrchestrator } from "../state/OrchestratorContext";

const KIND_META: Record<InboxDecision["kind"], { label: string; icon: typeof HelpCircle }> = {
  question: { label: "Question", icon: HelpCircle },
  solution_selection: { label: "Solution Selection", icon: Layers },
  merge_approval: { label: "Merge Approval", icon: GitPullRequest },
  permission: { label: "Permission", icon: ShieldAlert },
};

export function DecisionCard({
  item,
  compact = false,
  highlighted = false,
}: {
  item: InboxDecision;
  compact?: boolean;
  highlighted?: boolean;
}) {
  const { resolveDecision, stopSession } = useOrchestrator();
  const [searchParams, setSearchParams] = useSearchParams();
  const [open, setOpen] = useState(() => searchParams.get("decision") === item.id);
  const [policyError, setPolicyError] = useState<string | null>(null);
  const [freeText, setFreeText] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const meta = KIND_META[item.kind];
  const Icon = meta.icon;
  const shortRepo = item.repo.split("/")[1] ?? item.repo;

  useEffect(() => {
    if (searchParams.get("decision") === item.id) {
      setOpen(true);
    }
  }, [searchParams, item.id]);

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    if (!next && searchParams.get("decision") === item.id) {
      const updated = new URLSearchParams(searchParams);
      updated.delete("decision");
      setSearchParams(updated, { replace: true });
    }
  };

  const handleResolve = async (choice: string, typedMessage = false) => {
    setPolicyError(null);
    setSubmitting(true);
    try {
      const err = await resolveDecision(item, choice, typedMessage);
      if (err) {
        setPolicyError(err);
        return;
      }
      setFreeText("");
      handleOpenChange(false);
    } finally {
      setSubmitting(false);
    }
  };

  const handleStop = async () => {
    await stopSession(item.sessionId);
    handleOpenChange(false);
  };

  return (
    <Dialog.Root open={open} onOpenChange={handleOpenChange}>
      <Dialog.Trigger asChild>
        <button
          type="button"
          className={`decision-card decision-card-trigger ${item.resolved ? "resolved" : ""} ${
            highlighted ? "kb-selected" : ""
          }`}
        >
          {/* Row 1: Type badge + ticket + timestamp */}
          <div className="between" style={{ width: "100%" }}>
            <span className={`badge ${item.resolved ? "done" : "waiting"}`}>
              <Icon size={12} />
              {meta.label}
            </span>
            <span className="row mono muted" style={{ fontSize: 11.5, gap: 6 }}>
              <span style={{ color: "var(--state-running)", fontWeight: 500 }}>
                {shortRepo}
                {item.ticketNumber > 0 ? `#${item.ticketNumber}` : ""}
              </span>
              {item.createdAt && <span>· {item.createdAt}</span>}
            </span>
          </div>

          {/* Row 2: Crisp 1-2 line prompt */}
          <div className="decision-card-prompt" style={{ fontSize: compact ? 13 : 14 }}>
            {item.prompt}
          </div>

          {/* Row 3: Minimal contextual pill + action cue */}
          <div className="between" style={{ width: "100%", marginTop: 2 }}>
            {item.resolved ? (
              <span className="row" style={{ fontSize: 12, color: "var(--state-done)", gap: 5 }}>
                <CheckCircle2 size={13} />
                <span className="truncate">{item.resolution || "Resolved"}</span>
                {item.resolvedBy && item.resolvedBy !== "developer" && (
                  <span className="badge running" style={{ fontSize: 10, padding: "0 5px" }}>
                    External
                  </span>
                )}
              </span>
            ) : item.kind === "merge_approval" && item.headSha ? (
              <span className="row" style={{ gap: 6, minWidth: 0 }}>
                <span className="sha-pill">
                  <GitCommitHorizontal size={12} />
                  {item.headSha}
                </span>
                {item.prNumber && (
                  <span className="mono muted" style={{ fontSize: 11.5 }}>
                    PR #{item.prNumber}
                  </span>
                )}
              </span>
            ) : (
              <span className="muted truncate" style={{ fontSize: 12 }}>
                {item.options.length > 0
                  ? `${item.options.length} choices · ${item.askedBy}`
                  : `Response needed · ${item.askedBy}`}
              </span>
            )}

            <span className="decision-card-cta">
              {item.resolved ? "Details" : "Decide"} <ArrowRight size={13} />
            </span>
          </div>
        </button>
      </Dialog.Trigger>

      {/* Spacious Decision Detail Modal */}
      <Dialog.Portal>
        <Dialog.Overlay className="rx-dialog-overlay" />
        <Dialog.Content className="rx-dialog-content decision-modal">
          <div className="panel-header">
            <div className="row" style={{ gap: 8 }}>
              <span className={`badge ${item.resolved ? "done" : "waiting"}`}>
                <Icon size={12} />
                {meta.label}
              </span>
              <Link
                to={`/runs/${item.sessionId}`}
                onClick={() => handleOpenChange(false)}
                className="row mono"
                style={{
                  fontSize: 12,
                  color: "var(--state-running)",
                  textDecoration: "none",
                  gap: 4,
                }}
              >
                {item.repo}
                {item.ticketNumber > 0 ? `#${item.ticketNumber}` : ""}
                <ExternalLink size={12} />
              </Link>
            </div>
            <Dialog.Close asChild>
              <button type="button" className="btn ghost sm" aria-label="Close">
                <X size={15} />
              </button>
            </Dialog.Close>
          </div>

          <div className="panel-body col" style={{ gap: 16 }}>
            <div className="col" style={{ gap: 6 }}>
              <Dialog.Title style={{ margin: 0, fontSize: 17, fontWeight: 600, lineHeight: 1.35 }}>
                {item.prompt}
              </Dialog.Title>
              {item.summary && (
                <Dialog.Description
                  className="secondary"
                  style={{
                    margin: 0,
                    fontSize: 13.5,
                    lineHeight: 1.55,
                    whiteSpace: "pre-wrap",
                  }}
                >
                  {item.summary}
                </Dialog.Description>
              )}
            </div>

            {item.kind === "merge_approval" && item.headSha && (
              <div className="decision-sha-box col" style={{ gap: 8 }}>
                <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
                  <span className="sha-pill">
                    <GitCommitHorizontal size={13} />
                    HEAD {item.headSha}
                  </span>
                  {item.prNumber && <span className="badge running">PR #{item.prNumber}</span>}
                  {item.reviewVerdict && <span className="badge done">{item.reviewVerdict}</span>}
                </div>
                {item.checksSummary && (
                  <div className="mono secondary" style={{ fontSize: 12 }}>
                    {item.checksSummary}
                  </div>
                )}
                <div className="muted" style={{ fontSize: 12 }}>
                  Merge approval binds strictly to head commit{" "}
                  <span className="mono">{item.headSha}</span>. Any new commit invalidates this
                  approval.
                </div>
              </div>
            )}

            {policyError && (
              <div
                className="card"
                style={{
                  borderLeft: "3px solid var(--state-failed)",
                  color: "var(--state-failed)",
                  fontSize: 12.5,
                }}
              >
                {policyError}
              </div>
            )}

            {item.resolved ? (
              <div
                className="card row"
                style={{
                  borderLeft: "3px solid var(--state-done)",
                  color: "var(--state-done)",
                  gap: 8,
                  fontSize: 13.5,
                  fontWeight: 500,
                }}
              >
                <CheckCircle2 size={16} />
                <span>
                  Recorded decision: {item.resolution || "Resolved"}
                  {item.resolvedBy ? ` (by ${item.resolvedBy})` : ""}
                </span>
              </div>
            ) : (
              <div className="col" style={{ gap: 10 }}>
                {item.options.length > 0 && (
                  <div className="col" style={{ gap: 8 }}>
                    <div className="muted" style={{ fontSize: 12, fontWeight: 600 }}>
                      Choose an action
                    </div>
                    {item.options.map((opt) => (
                      <button
                        key={opt.id}
                        type="button"
                        disabled={submitting}
                        className={`decision-option ${
                          opt.recommended
                            ? item.kind === "merge_approval"
                              ? "approve"
                              : "recommended"
                            : ""
                        }`}
                        onClick={() => void handleResolve(opt.id)}
                      >
                        <div className="between" style={{ width: "100%", gap: 8 }}>
                          <span className="decision-option-title">{opt.label}</span>
                          {opt.recommended && (
                            <span
                              className={`badge ${
                                item.kind === "merge_approval" ? "done" : "running"
                              }`}
                            >
                              Recommended
                            </span>
                          )}
                        </div>
                        {opt.detail && <div className="decision-option-detail">{opt.detail}</div>}
                      </button>
                    ))}
                  </div>
                )}

                {item.allowFreeText && (
                  <div className="row" style={{ gap: 8 }}>
                    <input
                      className="field-input"
                      placeholder="Write a direct answer…"
                      value={freeText}
                      onChange={(e) => setFreeText(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && freeText.trim()) {
                          void handleResolve(freeText.trim(), true);
                        }
                      }}
                    />
                    <button
                      type="button"
                      className="btn primary sm"
                      disabled={submitting || !freeText.trim()}
                      onClick={() => void handleResolve(freeText.trim(), true)}
                    >
                      <Send size={12} /> Send
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="decision-modal-footer">
            <span className="mono muted" style={{ fontSize: 11.5 }}>
              role: {item.askedBy} · stage: {item.stage}
              {item.createdAt ? ` · ${item.createdAt}` : ""}
            </span>
            <div className="row" style={{ gap: 8 }}>
              {!item.resolved && (
                <button
                  type="button"
                  className="btn stop sm"
                  onClick={() => void handleStop()}
                >
                  <OctagonX size={13} /> Stop Run
                </button>
              )}
              <Dialog.Close asChild>
                <button type="button" className="btn sm">
                  Close
                </button>
              </Dialog.Close>
            </div>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
