import { Route, Routes } from "react-router-dom";
import { AuthProvider } from "./auth/AuthProvider";
import { ChatProvider } from "./chat/ChatProvider";
import { Layout } from "./components/Layout";
import { DevicePage } from "./pages/DevicePage";
import { RecallsPage } from "./pages/RecallsPage";
import { HistoryPage } from "./pages/HistoryPage";
import { LoginPage } from "./pages/LoginPage";
import { RegisterPage } from "./pages/RegisterPage";
import { SearchPage } from "./pages/SearchPage";

/** Routes only; the router itself is in main.tsx (tests use a MemoryRouter). */
export function App() {
  return (
    <AuthProvider>
      <ChatProvider>
        <Layout>
          <Routes>
            <Route path="/" element={<SearchPage />} />
            <Route path="/device/:kind/:entityId" element={<DevicePage />} />
            <Route path="/recalls" element={<RecallsPage />} />
            <Route path="/login" element={<LoginPage />} />
            <Route path="/register" element={<RegisterPage />} />
            <Route path="/history" element={<HistoryPage />} />
            <Route path="*" element={<SearchPage />} />
          </Routes>
        </Layout>
      </ChatProvider>
    </AuthProvider>
  );
}
