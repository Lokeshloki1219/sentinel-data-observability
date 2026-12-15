import { Route, Routes, useParams } from "react-router-dom";
import { Placeholder } from "./pages/Placeholder";
import { Shell } from "./shell/Shell";
import { SignIn } from "./shell/SignIn";
import { Split } from "./shell/Split";

function Inbox() {
  const { id } = useParams();
  // one h1 at every width: the chosen incident's (the list is hidden below 64rem), else the list's
  return (
    <Split
      list={<Placeholder level={id ? 2 : 1} title="Incidents" text="Incidents load here." />}
      incident={id
        ? <Placeholder title={`Incident ${id}`} text="The incident loads here." />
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
        <Route path="health" element={<Placeholder title="Health" text="Health for the chosen dataset loads here." />} />
        <Route path="flow" element={<Placeholder title="Flow" text="The stages of the chosen run load here." />} />
        <Route path="audit" element={<Placeholder title="Audit" text="The audit log loads here." />} />
        <Route path="settings/ai" element={<Placeholder title="AI settings" text="The AI provider settings load here." />} />
        <Route path="*" element={<Placeholder title="Page not found" text="Choose a page from the navigation above." />} />
      </Route>
    </Routes>
  );
}
