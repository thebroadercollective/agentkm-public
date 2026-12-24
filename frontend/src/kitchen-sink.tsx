// Standalone entry for the design-review kitchen sink (Task A1a). Mirrors
// main.tsx's mount pattern but stays outside the SPA route table — App.tsx
// is Task A1b's file, not this task's. Served via kitchen-sink.html.
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { KitchenSink } from "./dev/KitchenSink";
import "./index.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <KitchenSink />
  </StrictMode>,
);
