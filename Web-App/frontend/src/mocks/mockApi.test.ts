import { describe, expect, it } from "vitest";
import { NotFoundError, ServiceUnavailableError } from "../api/errors";
import { MOCK_QUESTIONS, MOCK_USER, createMockApi, pickMockAnswer } from "./mockApi";

const api = createMockApi({ search: 0, entity: 0, answer: 0 });

describe("mock answers cover every status in the handover (§5)", () => {
  const statuses = ["answered", "refused", "help", "scope", "unclear", "need_device", "not_found", "ambiguous", "budget", "error"];

  it.each(statuses)("%s", async (status) => {
    const example = MOCK_QUESTIONS.find((m) => m.answer === status)?.example ?? "asdf qwerty";
    const res = await api.answer(example, null);
    expect(res.status).toBe(status);
    expect(res.sections.length).toBeGreaterThan(0);
    expect(res.text).toBe(res.sections.map((s) => s.text).join("\n\n"));
  });

  it("every example question gives its listed answer", () => {
    for (const m of MOCK_QUESTIONS) expect(pickMockAnswer(m.example, null), m.example).toBe(m.answer);
  });

  it("refusal comes first when advice and facts are asked together", async () => {
    const res = await api.answer("Any deaths for the AcmeAir CPAP? Should I stop using it?", null);
    expect(res.status).toBe("answered");
    expect(res.sections[0]?.kind).toBe("medical_refusal");
  });

  it("every answered reply ends with the footer", async () => {
    for (const q of ["Was the AcmeAir CPAP recalled?", "glucosense", "Acme Infusion Pump recalls", "AcmeAir vs Acme Infusion"]) {
      const res = await api.answer(q, null);
      expect(res.sections.at(-1)?.kind, q).toBe("footer");
    }
  });

  it("an ambiguous choice re-asked with its entity gets that entity's answer", async () => {
    const amb = await api.answer("How many reports for acme pumps?", null);
    const choice = amb.search!.matches[1]!;
    const res = await api.answer("How many reports for acme pumps?", { entity_type: choice.type, entity_id: choice.id });
    expect(res.entities?.[0]?.id).toBe(choice.id);
  });

  it("'mock offline' simulates a network failure", async () => {
    await expect(api.answer("mock offline", null)).rejects.toBeInstanceOf(ServiceUnavailableError);
  });
});

describe("mock search and entity pages", () => {
  it("search filters by every word typed", async () => {
    const res = await api.search("acme pump");
    expect(res.hits.map((h) => h.entity_id)).toEqual(["dev:000000acme02"]);
  });

  it("each search hit with data opens an entity page; unknown ids are 404", async () => {
    const { hits } = await api.search("");
    for (const h of hits) {
      const page = await api.entity(h.kind, h.entity_id);
      expect(page.entity.id).toBe(h.entity_id);
    }
    await expect(api.entity("device", "dev:unknown")).rejects.toBeInstanceOf(NotFoundError);
  });
});

describe("mock mode: summaries by source", () => {
  it("search and device pages carry the same summary fields as the API", async () => {
    const res = await api.search("acme");
    expect(res.summary?.results).toBe(res.hits.length);
    expect(res.hits.every((h) => typeof h.recalls === "number" && typeof h.enforcement === "number")).toBe(true);
    const page = await api.entity(res.hits[0]!.kind, res.hits[0]!.entity_id);
    expect(page.source_summary?.filtered).toBe(false);
    expect(page.source_summary?.maude_reports).toBe(page.counts.total_reports);
  });
});

describe("mock accounts", () => {
  it("the example account can log in", async () => {
    const mock = createMockApi({ search: 0, entity: 0, answer: 0 });
    const { access_token } = await mock.login(MOCK_USER.username, MOCK_USER.password);
    expect(await mock.me(access_token)).toEqual({ username: "demo", full_name: "Demo User", has_recovery_code: false });
  });

  it("register, then log in with the new account", async () => {
    const mock = createMockApi({ search: 0, entity: 0, answer: 0 });
    const { recovery_code: code } = await mock.register({ username: "Emma", password: "s3cret pass" });
    expect(code).toMatch(/^[2-9A-HJKMNP-Z]{4}(-[2-9A-HJKMNP-Z]{4}){3}$/);
    const { access_token } = await mock.login("emma", "s3cret pass");
    expect(await mock.me(access_token)).toEqual({ username: "Emma", full_name: null, has_recovery_code: true });
  });

  it("resets a password with the recovery code, once", async () => {
    const mock = createMockApi({ search: 0, entity: 0, answer: 0 });
    const { recovery_code: code } = await mock.register({ username: "zed", password: "first password" });
    const { recovery_code: next } = await mock.resetPassword("ZED", code.toLowerCase(), "second password");
    expect(next).not.toBe(code);
    await expect(mock.login("zed", "second password")).resolves.toMatchObject({ token_type: "bearer" });
    await expect(mock.resetPassword("zed", code, "third password")).rejects.toMatchObject({
      httpStatus: 401,
      text: "Wrong username or recovery code.",
    });
    await expect(mock.resetPassword("demo", "AAAA-BBBB-CCCC-DDDD", "x")).rejects.toMatchObject({ httpStatus: 401 });
  });

  it("rejects a taken username (any case), a wrong password and a bad token", async () => {
    const mock = createMockApi({ search: 0, entity: 0, answer: 0 });
    await expect(mock.register({ username: "DEMO", password: "password123" })).rejects.toMatchObject({ httpStatus: 409 });
    await expect(mock.login("demo", "wrong")).rejects.toMatchObject({ httpStatus: 401, text: "Wrong username or password." });
    await expect(mock.me("not-a-token")).rejects.toMatchObject({ httpStatus: 401 });
  });
});

describe("mock history", () => {
  it("keeps history only for the logged-in user, newest first", async () => {
    let token: string | null = null;
    const mock = createMockApi({ search: 0, entity: 0, answer: 0 }, () => token);
    await mock.answer("not saved", null);                    // nobody logged in
    await expect(mock.history()).rejects.toMatchObject({ httpStatus: 401 });

    token = (await mock.login(MOCK_USER.username, MOCK_USER.password)).access_token;
    await mock.answer("first", null);
    await mock.answer("second", null, { about: "AcmeAir" });
    await mock.recordSearch("acme");
    const h = await mock.history();
    expect(h.chat.map((c) => c.question)).toEqual(["second", "first"]);
    expect(h.chat[0]?.about).toBe("AcmeAir");
    expect(h.searches.map((s) => s.query)).toEqual(["acme"]);
  });
});

describe("mock deleting", () => {
  it("deletes the history, and the account only with the right password", async () => {
    let token: string | null = null;
    const mock = createMockApi({ search: 0, entity: 0, answer: 0 }, () => token);
    await mock.register({ username: "zoe", password: "long password" });
    token = (await mock.login("zoe", "long password")).access_token;
    await mock.answer("first", null);
    await mock.deleteHistory();
    expect((await mock.history()).chat).toEqual([]);
    await expect(mock.deleteAccount("wrong")).rejects.toMatchObject({ httpStatus: 401, text: "Wrong password." });
    await mock.deleteAccount("long password");
    await expect(mock.login("zoe", "long password")).rejects.toMatchObject({ httpStatus: 401 });
    await expect(mock.history()).rejects.toMatchObject({ httpStatus: 401 });
  });
});


describe("mock watchlist", () => {
  it("saves devices and companies, then confirms and stops the weekly e-mail", async () => {
    let token: string | null = null;
    const mock = createMockApi({ search: 0, entity: 0, answer: 0 }, () => token);
    await expect(mock.watchlist()).rejects.toMatchObject({ httpStatus: 401 });

    token = (await mock.login(MOCK_USER.username, MOCK_USER.password)).access_token;
    const w = await mock.saveWatchlist(["dev:000000acme01", "dev:000000acme01"], ["example medical"]);
    expect(w.devices).toEqual([{ entity_id: "dev:000000acme01", title: "AcmeAir CPAP", subtitle: expect.any(String) }]);
    expect(w.companies[0]?.title).toBe("Example Medical Inc.");
    await expect(mock.saveWatchlist(["example medical"], [])).rejects.toMatchObject({ httpStatus: 422 });

    await expect(mock.setWatchlistEmail("nope")).rejects.toMatchObject({ httpStatus: 422 });
    expect((await mock.setWatchlistEmail("demo@example.com")).status).toBe("pending");
    await mock.confirmWatchlistEmail("mock-token-demo");
    expect(await mock.watchlist()).toMatchObject({ status: "active", email: "demo@example.com", pending_email: null });

    // A new address waits; the confirmed one stays until it is confirmed, or comes back on re-entry.
    expect(await mock.setWatchlistEmail("demo@work.example")).toMatchObject(
      { status: "active", email: "demo@example.com", pending_email: "demo@work.example" });
    expect((await mock.setWatchlistEmail("Demo@Example.com")).pending_email).toBeNull();
    await expect(mock.confirmWatchlistEmail("mock-token-demo")).rejects.toMatchObject({ httpStatus: 400 });
    await mock.setWatchlistEmail("demo@work.example");
    await mock.confirmWatchlistEmail("mock-token-demo");
    expect(await mock.watchlist()).toMatchObject({ email: "demo@work.example", pending_email: null });

    await mock.unsubscribeWatchlist("mock-token-demo");
    expect(await mock.watchlist()).toMatchObject({ status: "none", email: null, pending_email: null });
  });
});
