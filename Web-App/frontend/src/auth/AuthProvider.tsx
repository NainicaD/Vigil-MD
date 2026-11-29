import type { ReactNode } from "react";
import { AuthContext, useAuthController } from "./authStore";

export function AuthProvider({ children }: { children: ReactNode }) {
  const controller = useAuthController();
  return <AuthContext.Provider value={controller}>{children}</AuthContext.Provider>;
}
