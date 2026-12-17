import { Route, Routes, useParams } from "react-router-dom";
import { AiSettings } from "./pages/AiSettings";
import { Audit } from "./pages/Audit";
import { Flow } from "./pages/Flow";
import { Health } from "./pages/Health";
import { Incident } from "./pages/Incident";
import { Incidents } from "./pages/Incidents";
import { Placeholder } from "./pages/Placeholder";
import { Shell } from "./shell/Shell";
import { SignIn } from "./shell/SignIn";
import { Split } from "./shell/Split";

function Inbox() {
  const { id } = useParams();
  // one h1 at every width: the chosen incident's (the list is hidden below 64rem), else the list's
  return (
    <Split
      list={<Incidents />}
      incident={id
        ? <Incident />
        : <Placeholder level={2} title="No incident selected" text="Choose an incident from the list." />}
    />
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/sign-in" element={<SignIn />} />
      <Route element={<Shell />}>
        <Route index element={<Inbox />} />
        <Route path="incidents/:id" element={<Inbox />} />
        <Route path="health" element={<Health />} />
        <Route path="flow" element={<Flow />} />
        <Route path="audit" element={<Audit />} />
        <Route path="settings/ai" element={<AiSettings />} />
        <Route path="*" element={<Placeholder title="Page not found" text="Choose a page from the navigation above." />} />
      </Route>
    </Routes>
  );
}
