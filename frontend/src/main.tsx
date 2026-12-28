import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import App from "./App";
import DemoPage from "./pages/DemoPage";
import Landing from "./pages/Landing";
import LineDetailPage from "./pages/LineDetailPage";
import NotFoundPage from "./pages/NotFoundPage";
import ReconcilePage from "./pages/ReconcilePage";
import "./styles/tokens.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<App />}>
          <Route index element={<Landing />} />
          <Route path="demo" element={<DemoPage />} />
          <Route path="demo/lines/:lineId" element={<LineDetailPage />} />
          <Route path="demo/exceptions/:lineId" element={<LineDetailPage />} />
          <Route path="reconcile" element={<ReconcilePage />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
    </BrowserRouter>
  </React.StrictMode>
);
