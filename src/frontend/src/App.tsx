import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Shell } from "./components/Shell";
import { OrchestratorProvider } from "./state/OrchestratorContext";
import { DecisionInboxView } from "./views/DecisionInboxView";
import { GithubTreeView } from "./views/GithubTreeView";
import { RunDetailView } from "./views/RunDetailView";
import { TimelineView } from "./views/TimelineView";
import { UsageView } from "./views/UsageView";

export function App() {
  return (
    <OrchestratorProvider>
      <BrowserRouter>
        <Shell>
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
        </Shell>
      </BrowserRouter>
    </OrchestratorProvider>
  );
}
