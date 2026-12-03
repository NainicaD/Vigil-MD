import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { useAuthController } from "./authStore";

vi.mock("../api/client", () => ({
  api: {
    login: vi.fn().mockResolvedValue({ access_token: "token-123", token_type: "bearer" }),
    me: vi.fn().mockResolvedValue({ username: "emma", full_name: null }),
    deleteAccount: vi.fn().mockResolvedValue(undefined),
  },
}));

describe("useAuthController", () => {
  it("runs onDeleted while the user is still logged in, then logs out", async () => {
    const { result } = renderHook(() => useAuthController());
    await act(() => result.current.login("emma", "s3cret pass"));
    expect(result.current.user?.username).toBe("emma");

    let userWhenDeleted: unknown = "not called";
    const latest = result;
    await act(() => result.current.deleteAccount("s3cret pass", () => (userWhenDeleted = latest.current.user)));
    expect(userWhenDeleted).toEqual({ username: "emma", full_name: null }); // the page can show "deleted" first
    expect(result.current.user).toBeNull();
  });
});
