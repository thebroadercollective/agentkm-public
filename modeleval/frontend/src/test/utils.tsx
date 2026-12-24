import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

import { REGISTRY } from "../api/mock/data";
import { RegistryProvider } from "../lib/registry";

/** Renders `el` at `path` (matched by `pattern`) inside the router and the mock registry. */
export function renderAt(el: ReactElement, path = "/", pattern = "*") {
  return render(
    <RegistryProvider value={REGISTRY}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={pattern} element={el} />
        </Routes>
      </MemoryRouter>
    </RegistryProvider>,
  );
}
