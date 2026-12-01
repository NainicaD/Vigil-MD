import { describe, expect, it } from "vitest";
import { returnPath } from "../routes";
import { tokenExpiry } from "./authStore";
import { validateRegister } from "./validate";

const ok = { username: "emma", fullName: "", password: "s3cret pass", confirm: "s3cret pass" };

describe("validateRegister (matches api/auth.py)", () => {
  it("accepts a valid form", () => {
    expect(validateRegister(ok)).toEqual({});
  });

  it.each([
    ["ab", "too short"],
    ["a".repeat(21), "too long"],
    ["no spaces", "space"],
    ["x'; DROP", "other characters"],
  ])("rejects the username %j (%s)", (username) => {
    expect(validateRegister({ ...ok, username }).username).toBeTruthy();
  });

  it("allows dots, dashes and underscores", () => {
    expect(validateRegister({ ...ok, username: "a.b-c_d" })).toEqual({});
  });

  it("measures the password limit in bytes, as bcrypt does", () => {
    const longChars = "é".repeat(37); // 37 characters, 74 bytes
    expect(validateRegister({ ...ok, password: longChars, confirm: longChars }).password).toMatch(/too long/);
    const p72 = "p".repeat(72);
    expect(validateRegister({ ...ok, password: p72, confirm: p72 })).toEqual({});
  });

  it("only reports a mismatch once the password itself is fine", () => {
    expect(validateRegister({ ...ok, password: "short", confirm: "other" })).toEqual({ password: expect.any(String) });
    expect(validateRegister({ ...ok, confirm: "other" })).toEqual({ confirm: "The passwords don't match." });
  });

  it("limits the full name to 100 characters", () => {
    expect(validateRegister({ ...ok, fullName: "n".repeat(101) }).fullName).toBeTruthy();
  });
});

describe("tokenExpiry", () => {
  const jwt = (payload: object) => `h.${btoa(JSON.stringify(payload)).replace(/=+$/, "")}.s`;

  it("reads exp as milliseconds", () => {
    expect(tokenExpiry(jwt({ sub: "emma", exp: 1_800_000_000 }))).toBe(1_800_000_000_000);
  });

  it("returns null for anything else", () => {
    expect(tokenExpiry("not-a-token")).toBeNull();
    expect(tokenExpiry(jwt({ sub: "emma" }))).toBeNull();
  });
});

describe("returnPath (no redirects off the site)", () => {
  it.each([
    [{ from: "/device/device/dev%3A1" }, "/device/device/dev%3A1"],
    [{ from: "/?q=pump" }, "/?q=pump"],
    [{ from: "//evil.example" }, "/"],
    [{ from: "/\\evil.example" }, "/"],
    [{ from: "https://evil.example" }, "/"],
    [{ from: "/login" }, "/"],
    [{ from: "/register?x=1" }, "/"],
    [null, "/"],
    ["/device", "/"],
  ])("%j -> %s", (state, expected) => {
    expect(returnPath(state)).toBe(expected);
  });
});
