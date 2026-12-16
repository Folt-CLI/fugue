import { Suspense, lazy } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Shell } from "./components/Shell";
import { OrchestratorProvider } from "./state/OrchestratorContext";
import { DecisionInboxView } from "./views/DecisionInboxView";

const GithubTreeView = lazy(() =>
  import("./views/GithubTreeView").then((m) => ({ default: m.GithubTreeView })),
);
const RunDetailView = lazy(() =>
  import("./views/RunDetailView").then((m) => ({ default: m.RunDetailView })),
);
const TimelineView = lazy(() =>
  import("./views/TimelineView").then((m) => ({ default: m.TimelineView })),
);
const UsageView = lazy(() =>
  import("./views/UsageView").then((m) => ({ default: m.UsageView })),
);

export function App() {
  return (
    <OrchestratorProvider>
      <BrowserRouter>
        <Shell>
          <Suspense
            fallback={
              <div className="panel" style={{ flex: 1, padding: 24 }}>
                <div className="muted" style={{ fontSize: 13 }}>
                  Loading view…
                </div>
              </div>
            }
          >
            <Routes>
              <Route path="/" element={<DecisionInboxView />} />
              <Route path="/github" element={<GithubTreeView />} />
              <Route path="/runs/:runId" element={<RunDetailView />} />
              <Route path="/runs/:runId/review" element={<RunDetailView />} />
              <Route path="/runs/:runId/transcript" element={<RunDetailView />} />
              <Route path="/timeline" element={<TimelineView />} />
              <Route path="/usage" element={<UsageView />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </Suspense>
        </Shell>
      </BrowserRouter>
    </OrchestratorProvider>
  );
}
