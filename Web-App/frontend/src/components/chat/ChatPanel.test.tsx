import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiMessageError, ServiceUnavailableError } from "../../api/errors";
import { MAX_QUESTION_LENGTH, type AnswerResponse } from "../../api/types";
import { ChatProvider } from "../../chat/ChatProvider";
import { useChat, type PageEntity } from "../../chat/chatStore";
import ambiguous from "../../mocks/answers/ambiguous.json";
import answeredCompare from "../../mocks/answers/answered-compare.json";
import answeredLong from "../../mocks/answers/answered-long.json";
import withRefusal from "../../mocks/answers/answered-with-refusal.json";
import answered from "../../mocks/answers/answered.json";
import budget from "../../mocks/answers/budget.json";
import compareTable from "../../mocks/answers/compare-table.json";
import ranking from "../../mocks/answers/ranking.json";
import rankingRecalls from "../../mocks/answers/ranking-recalls.json";
import rankingYears from "../../mocks/answers/ranking-years.json";
import pmaAnswer from "../../mocks/answers/pma.json";
import recallList from "../../mocks/answers/recall-list.json";
import recallListDevice from "../../mocks/answers/recall-list-device.json";
import error from "../../mocks/answers/error.json";
import help from "../../mocks/answers/help.json";
import needDevice from "../../mocks/answers/need_device.json";
import notFound from "../../mocks/answers/not_found.json";
import refused from "../../mocks/answers/refused.json";
import scope from "../../mocks/answers/scope.json";
import unclear from "../../mocks/answers/unclear.json";
import { ChatPanel } from "./ChatPanel";

const answer = vi.fn();
const suggestions = vi.fn();
vi.mock("../../api/client", () => ({
  api: {
    answer: (...args: unknown[]) => answer(...args),
    suggestions: (...args: unknown[]) => suggestions(...args),
  },
}));

function SetPageEntity({ value }: { value: PageEntity }) {
  const { setPageEntity } = useChat();
  useEffect(() => setPageEntity(value), [setPageEntity, value]);
  return null;
}

function renderPanel(pageEntity?: PageEntity) {
  return render(
    <MemoryRouter>
      <ChatProvider>
        {pageEntity && <SetPageEntity value={pageEntity} />}
        <ChatPanel />
      </ChatProvider>
    </MemoryRouter>,
  );
}

async function ask(question: string) {
  const input = screen.getByLabelText("Your question");
  await userEvent.type(input, `${question}{Enter}`);
}

function lastReply(): HTMLElement {
  const replies = document.querySelectorAll<HTMLElement>(".reply:not(.reply-pending)");
  return replies[replies.length - 1]!;
}

const reply = (r: unknown) => answer.mockResolvedValueOnce(r as AnswerResponse);

beforeEach(() => {
  answer.mockReset();
  suggestions.mockReset();
  suggestions.mockResolvedValue({ suggestions: [] });
});

describe("short-term memory: the previous turn as context", () => {
  const contextOf = (call: number) => (answer.mock.calls[call]?.[2] as { context?: unknown } | undefined)?.context;

  it("sends no context with the first question", async () => {
    reply(needDevice);
    renderPanel();
    await ask("are there any deaths associated to this");
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(1));
    expect(contextOf(0)).toBeUndefined();
  });

  it("sends the previous question and its status, so a device name answers it", async () => {
    reply(needDevice);
    reply({ ...answered, context_used: "previous_question" });
    renderPanel();
    await ask("are there any deaths associated to this");
    await waitFor(() => expect(lastReply()).toHaveTextContent("Which device do you mean?"));
    await ask("AcmeAir");
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(2));
    expect(answer.mock.calls[1]?.[1]).toBeNull();
    expect(contextOf(1)).toEqual({
      previous_question: "are there any deaths associated to this",
      previous_status: "need_device",
      entity: null,
    });
    // the user sees that the earlier question was used
    expect(await screen.findByText("About: AcmeAir CPAP (from your previous question)")).toBeInTheDocument();
  });

  it("sends the previous answer's entity when it had exactly one", async () => {
    reply(answered);
    reply(answeredCompare);
    reply(help);
    renderPanel();
    await ask("Was the AcmeAir CPAP recalled?");
    await waitFor(() => expect(lastReply()).toHaveTextContent("AcmeAir"));
    await ask("what about recalls?");
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(2));
    expect(contextOf(1)).toMatchObject({ previous_status: "answered", entity: { entity_type: "device", entity_id: "dev:000000acme01" } });
    await waitFor(() => expect(document.querySelectorAll(".reply:not(.reply-pending)")).toHaveLength(2));
    await ask("and deaths?");
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(3));
    // two found entities in the comparison: no single entity to carry over
    expect(contextOf(2)).toMatchObject({ entity: null });
  });

  it("sends no context with a page entity", async () => {
    reply(answered);
    reply(answered);
    renderPanel({ entity: { entity_type: "device", entity_id: "dev:000000acme01" }, title: "AcmeAir CPAP" });
    await ask("Any recalls?");
    await waitFor(() => expect(lastReply()).toBeTruthy());
    await ask("Any deaths?");
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(2));
    expect(contextOf(1)).toBeUndefined();
    expect(answer.mock.calls[1]?.[1]).toEqual({ entity_type: "device", entity_id: "dev:000000acme01" });
  });

  it("Clear drops the memory with the conversation", async () => {
    reply(needDevice);
    reply(help);
    renderPanel();
    await ask("any deaths?");
    await waitFor(() => expect(lastReply()).toBeTruthy());
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    await ask("DreamStation");
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(2));
    expect(contextOf(1)).toBeUndefined();
  });

  it("Try again resends the same context", async () => {
    reply(needDevice);
    answer.mockImplementationOnce(async () => {
      throw new ServiceUnavailableError("network");
    });
    reply(answered);
    renderPanel();
    await ask("any deaths?");
    await waitFor(() => expect(lastReply()).toBeTruthy());
    await ask("AcmeAir");
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(3));
    expect(contextOf(2)).toEqual(contextOf(1));
    expect(contextOf(2)).toMatchObject({ previous_status: "need_device" });
  });
});

describe("statuses from /api/answer (handover §5)", () => {
  it("answered: all sections in the order received, footer last", async () => {
    reply(answered);
    renderPanel();
    await ask("Was the AcmeAir CPAP recalled?");
    await waitFor(() => expect(lastReply()).toBeTruthy());
    const shown = Array.from(lastReply().querySelectorAll(".section"), (el) =>
      [...el.classList].find((c) => c.startsWith("section-")),
    );
    expect(shown).toEqual(["section-headline", "section-counts", "section-problems", "section-recalls", "section-footer"]);
    expect(lastReply()).toHaveTextContent("Reports without a UDI are not linked to a device");
  });

  it("answered with advice asked: the refusal comes first, unchanged, not styled as an error", async () => {
    reply(withRefusal);
    renderPanel();
    await ask("Any deaths for the AcmeAir CPAP? Should I stop using it?");
    await waitFor(() => expect(lastReply()).toBeTruthy());
    const first = lastReply().querySelector(".section")!;
    expect(first).toHaveClass("refusal-note");
    expect(first.textContent).toBe(withRefusal.sections[0]!.text);
    expect(within(lastReply()).queryByRole("alert")).toBeNull();
  });

  it("refused: the refusal text only", async () => {
    reply({ ...refused, sections: [...refused.sections, { kind: "headline", text: "should not show" }] });
    renderPanel();
    await ask("Should I stop using it?");
    await waitFor(() => expect(lastReply()).toBeTruthy());
    expect(lastReply().querySelectorAll(".section")).toHaveLength(1);
    expect(lastReply()).not.toHaveTextContent("should not show");
  });

  it.each([
    ["help", help],
    ["scope", scope],
    ["unclear", unclear],
    ["budget", budget],
  ])("%s: the fixed text", async (_name, fixture) => {
    reply(fixture);
    renderPanel();
    await ask("a question");
    await waitFor(() => expect(lastReply()).toBeTruthy());
    const last = fixture.sections[fixture.sections.length - 1]!;
    expect(lastReply()).toHaveTextContent(last.text.replace(/\*\*/g, ""));
  });

  it("need_device: the text, and the focus goes back to the input", async () => {
    reply(needDevice);
    renderPanel();
    await ask("How many deaths were reported?");
    await waitFor(() => expect(lastReply()).toHaveTextContent("Which device do you mean?"));
    await waitFor(() => expect(screen.getByLabelText("Your question")).toHaveFocus());
  });

  it("not_found: the text and a link to the search page", async () => {
    reply(notFound);
    renderPanel();
    await ask("Recalls for xyz");
    await waitFor(() => expect(lastReply()).toHaveTextContent("couldn't find"));
    expect(within(lastReply()).getByRole("link", { name: /search the device list/i })).toHaveAttribute("href", "/");
  });

  it("ambiguous: each choice is a button that re-sends the question with that entity", async () => {
    reply(ambiguous);
    reply(answeredLong);
    renderPanel();
    await ask("How many reports for acme pumps?");
    const group = await screen.findByRole("group", { name: /choose the one you mean/i });
    const buttons = within(group).getAllByRole("button");
    expect(buttons).toHaveLength(ambiguous.search.matches.length);
    expect(lastReply()).toHaveTextContent("matches more than one entry"); // whole text shown

    const choice = ambiguous.search.matches[1]!;
    await userEvent.click(within(group).getByRole("button", { name: choice.title }));
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(2));
    expect(answer.mock.calls[1]?.[0]).toBe("How many reports for acme pumps?");
    expect(answer.mock.calls[1]?.[1]).toEqual({ entity_type: choice.type, entity_id: choice.id });
  });

  it("error: the text and a Try again button that asks again", async () => {
    reply(error);
    reply(answered);
    renderPanel();
    await ask("Was the AcmeAir CPAP recalled?");
    await waitFor(() => expect(lastReply()).toHaveTextContent("I can't reach the FDA data right now"));
    await userEvent.click(within(lastReply()).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(2));
    expect(answer.mock.calls[1]).toEqual(answer.mock.calls[0]);
  });

  it("an API error with its own text (e.g. rate limit): that text, with Try again", async () => {
    const text = "Too many questions in a minute. Please wait a moment and try again.";
    answer.mockImplementationOnce(async () => {
      throw new ApiMessageError(429, "rate_limited", text);
    });
    renderPanel();
    await ask("Was the AcmeAir CPAP recalled?");
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.queryByText("Can't reach the service, please try again.")).toBeNull();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });

  it("network failure or timeout: the short service message, with Try again", async () => {
    answer.mockImplementationOnce(async () => {
      throw new ServiceUnavailableError("timeout");
    });
    renderPanel();
    await ask("Was the AcmeAir CPAP recalled?");
    expect(await screen.findByText("Can't reach the service, please try again.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  });
});

describe("chat behaviour (handover §3, §5)", () => {
  it("shows 'Looking this up…' and blocks a second send until the answer arrives", async () => {
    let resolve!: (r: AnswerResponse) => void;
    answer.mockImplementationOnce(() => new Promise<AnswerResponse>((r) => (resolve = r)));
    renderPanel();
    await ask("first question");
    expect(screen.getByText("Looking this up…")).toBeInTheDocument();
    await ask("second question");
    expect(answer).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: /wait/i })).toBeDisabled();
    resolve(help as AnswerResponse);
    await waitFor(() => expect(screen.queryByText("Looking this up…")).toBeNull());
  });

  it("limits a question to the API's 1000 characters", () => {
    renderPanel();
    expect(MAX_QUESTION_LENGTH).toBe(1000);
    expect(screen.getByLabelText("Your question")).toHaveAttribute("maxlength", "1000");
  });

  it("sends entity: null when no device page is open", async () => {
    reply(help);
    renderPanel();
    await ask("What can you do?");
    await waitFor(() => expect(answer).toHaveBeenCalled());
    expect(answer.mock.calls[0]?.[1]).toBeNull();
  });

  it("on a device page, sends that device as entity", async () => {
    reply(answered);
    renderPanel({ entity: { entity_type: "device", entity_id: "dev:000000acme01" }, title: "AcmeAir CPAP" });
    expect(await screen.findByText("AcmeAir CPAP")).toBeInTheDocument(); // "Questions here are about…"
    await ask("Any recalls?");
    await waitFor(() => expect(answer).toHaveBeenCalled());
    expect(answer.mock.calls[0]?.[1]).toEqual({ entity_type: "device", entity_id: "dev:000000acme01" });
  });

  it("report excerpts with <script> show as text", async () => {
    reply(answeredLong);
    renderPanel();
    await ask("What do reports say about the GlucoSense insulin system?");
    await waitFor(() => expect(lastReply()).toHaveTextContent("<script>alert('x')</script>"));
    expect(lastReply().querySelector("script, img, a[href^='https://example.org']")).toBeNull();
  });
});


describe("rankings and comparisons (answer data)", () => {
  it("shows a ranking's rows in order, as links to their pages", async () => {
    reply(ranking);
    renderPanel();
    await ask("Which insulin pumps had the most deaths in 2025?");
    await waitFor(() => expect(lastReply().querySelector(".ranking-list")).not.toBeNull());
    const items = within(lastReply()).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Unnamed device");
    expect(items[0]).toHaveTextContent("6 death reports");
    const links = within(lastReply().querySelector(".ranking-list")!).getAllByRole("link");
    expect(links[0]).toHaveAttribute("href", "/device/device/dev%3Ana");
    expect(lastReply()).toHaveTextContent("Devices with the most death reports in 2025");
    expect(lastReply()).toHaveTextContent("FDA product codes counted");            // the note section
    expect(within(lastReply()).queryByText(/recall finder/i)).toBeNull();
  });

  it("offers the recall finder with the ranking's filters", async () => {
    reply(rankingRecalls);
    renderPanel();
    await ask("Top 3 manufacturers by Class I recalls since 2022");
    const finder = await within(lastReply()).findByRole("link", { name: "Open these recalls in the recall finder" });
    expect(finder).toHaveAttribute("href", "/recalls?class=I&year_from=2022");
    const firm = within(lastReply().querySelector(".ranking-list")!).getAllByRole("link")[0]!;
    expect(firm.getAttribute("href")).toMatch(/^\/recalls\?class=I&year_from=2022&manufacturer=/);
  });

  it("links each year of a recall ranking to that year in the finder", async () => {
    reply(rankingYears);
    renderPanel();
    await ask("What year had the most device recalls?");
    await waitFor(() => expect(lastReply().querySelector(".ranking-list")).not.toBeNull());
    const first = within(lastReply().querySelector(".ranking-list")!).getAllByRole("link")[0]!;
    expect(first.getAttribute("href")).toMatch(/^\/recalls\?year_from=(\d{4})&year_to=\1$/);
  });

  it("shows a comparison as a table with the entries as linked column headings", async () => {
    reply(compareTable);
    renderPanel();
    await ask("Compare deaths for the DreamStation vs the AirSense 10");
    const table = await within(lastReply()).findByRole("table");
    const heads = within(table).getAllByRole("columnheader");
    expect(heads).toHaveLength(3);
    expect(within(heads[1]!).getByRole("link")).toHaveAttribute("href", "/device/device/dev%3Af0cdc15b4d63");
    expect(within(table).getByRole("rowheader", { name: "Death reports" })).toBeInTheDocument();
    expect(lastReply()).toHaveTextContent("Counts are reports, not failure rates");
    expect(lastReply().querySelector(".safe-text ul")).toBeNull();                 // no list copy of the table
  });

  it("falls back to the text when an answer has no data", async () => {
    const noData = Object.fromEntries(Object.entries(ranking).filter(([key]) => key !== "ranking"));
    reply(noData);
    renderPanel();
    await ask("Which insulin pumps had the most deaths in 2025?");
    await waitFor(() => expect(lastReply()).toHaveTextContent("Unnamed device"));
    expect(lastReply().querySelector(".ranking-list")).toBeNull();
    expect(lastReply().querySelector(".safe-text li")).not.toBeNull();
  });
});


describe("panel width (wide screens)", () => {
  // A 1600px window: half is 800px, the widest a drag allows is 992px (room for the sidebar and page).
  const wideWindow = () => vi.stubGlobal("innerWidth", 1600);
  const handle = () => screen.getByRole("separator", { name: "Resize the assistant" });
  const panelWidth = () => document.getElementById("chat-panel")!.style.width;

  it("resizes with the arrow keys on its edge, within limits", async () => {
    wideWindow();
    renderPanel();
    expect(handle()).toHaveAttribute("aria-valuenow", "420");
    expect(handle()).toHaveAttribute("aria-valuemin", "320");
    expect(handle()).toHaveAttribute("aria-valuemax", "992");

    handle().focus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(handle()).toHaveAttribute("aria-valuenow", "460");
    expect(panelWidth()).toBe("460px");
    await userEvent.keyboard("{ArrowRight}{ArrowRight}");
    expect(panelWidth()).toBe("380px");
    await userEvent.keyboard("{Home}");
    expect(panelWidth()).toBe("320px");
    await userEvent.keyboard("{End}");
    expect(panelWidth()).toBe("992px");
    vi.unstubAllGlobals();
  });

  it("resizes by dragging its left edge, and the tab still goes back to normal", () => {
    wideWindow();
    renderPanel();
    const panel = document.getElementById("chat-panel")!;
    fireEvent.pointerDown(handle(), { button: 0, clientX: 1000, pointerId: 1 });
    expect(document.body).toHaveClass("chat-resizing");
    act(() => {
      handle().dispatchEvent(new MouseEvent("pointermove", { clientX: 600 })); // 400px to the left
    });
    expect(panelWidth()).toBe("820px");
    act(() => {
      handle().dispatchEvent(new MouseEvent("pointerup"));
    });
    expect(document.body).not.toHaveClass("chat-resizing");

    // Wider than half the screen: the tab offers "narrow", which drops the dragged width.
    fireEvent.click(screen.getByRole("button", { name: "Make the assistant narrow" }));
    expect(panelWidth()).toBe("");
    expect(panel).not.toHaveClass("chat-panel-wide");
    expect(handle()).toHaveAttribute("aria-valuenow", "420");
    vi.unstubAllGlobals();
  });

  it("marks the × as the phone-only close button", () => {
    renderPanel();
    // Hidden by CSS above 720px, where the top bar's "Close assistant" and Esc close the panel.
    expect(screen.getByRole("button", { name: "Close the assistant" })).toHaveClass("chat-close");
  });

  it("switches between the normal width and half the screen", async () => {
    renderPanel();
    const panel = document.getElementById("chat-panel")!;
    const widen = screen.getByRole("button", { name: "Make the assistant half the screen" });
    expect(widen).toHaveAttribute("aria-pressed", "false");
    expect(panel).not.toHaveClass("chat-panel-wide");
    await userEvent.click(widen);
    expect(panel).toHaveClass("chat-panel-wide");
    const narrow = screen.getByRole("button", { name: "Make the assistant narrow" });
    expect(narrow).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(narrow);
    expect(panel).not.toHaveClass("chat-panel-wide");
  });

  it("keeps the width while the conversation goes on, and stores nothing", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    reply(answered);
    renderPanel();
    await userEvent.click(screen.getByRole("button", { name: "Make the assistant half the screen" }));
    await ask("Was the AcmeAir CPAP recalled?");
    await waitFor(() => expect(lastReply()).toHaveTextContent("AcmeAir"));
    expect(document.getElementById("chat-panel")).toHaveClass("chat-panel-wide");
    expect(setItem).not.toHaveBeenCalled();
    setItem.mockRestore();
  });
});


describe("suggested questions", () => {
  const starter = { text: "What is a Class I recall?", entity: null };
  const aboutDevice = { text: "How many reports does AcmeAir have?", entity: { entity_type: "device", entity_id: "dev:000000acme01" } };

  it("shows starter questions in an empty chat; a click sends one, marked as suggested", async () => {
    suggestions.mockResolvedValue({ suggestions: [aboutDevice, starter] });
    reply(answered);
    renderPanel();
    const group = await screen.findByRole("group", { name: "Example questions" });
    expect(suggestions).toHaveBeenCalledWith(null, expect.anything());
    await userEvent.click(within(group).getByRole("button", { name: aboutDevice.text }));
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(1));
    const [question, entity, opts] = answer.mock.calls[0]!;
    expect(question).toBe(aboutDevice.text);
    expect(entity).toEqual(aboutDevice.entity);
    expect(opts).toMatchObject({ suggested: true });
    expect(screen.queryByRole("group", { name: "Example questions" })).toBeNull();      // chat no longer empty
  });

  it("asks for a device page's own starters", async () => {
    renderPanel({ entity: { entity_type: "device", entity_id: "dev:000000acme01" }, title: "AcmeAir" });
    await waitFor(() => expect(suggestions).toHaveBeenCalled());
    expect(suggestions.mock.calls.at(-1)?.[0]).toEqual({ entity_type: "device", entity_id: "dev:000000acme01" });
  });

  it("shows follow-ups under the newest reply only", async () => {
    const withNext = { ...answered, suggestions: [aboutDevice] };
    reply(withNext);
    reply({ ...help, suggestions: [starter] });
    renderPanel();
    await ask("Was the AcmeAir CPAP recalled?");
    await screen.findByRole("group", { name: "Suggested next questions" });
    await ask("help");
    await waitFor(() => expect(document.querySelectorAll(".reply:not(.reply-pending)")).toHaveLength(2));
    const groups = screen.getAllByRole("group", { name: "Suggested next questions" });
    expect(groups).toHaveLength(1);
    expect(within(groups[0]!).getByRole("button", { name: starter.text })).toBeInTheDocument();
  });

  it("sends a follow-up without the previous turn when it has its own entry", async () => {
    reply({ ...answered, suggestions: [aboutDevice] });
    reply(answered);
    renderPanel();
    await ask("Was the AcmeAir CPAP recalled?");
    const group = await screen.findByRole("group", { name: "Suggested next questions" });
    await userEvent.click(within(group).getByRole("button", { name: aboutDevice.text }));
    await waitFor(() => expect(answer).toHaveBeenCalledTimes(2));
    const opts = answer.mock.calls[1]![2] as Record<string, unknown>;
    expect(opts.context).toBeUndefined();
    expect(opts.suggested).toBe(true);
  });

  it("works without starters when the suggestions call fails", async () => {
    suggestions.mockRejectedValue(new Error("down"));
    reply(answered);
    renderPanel();
    await waitFor(() => expect(suggestions).toHaveBeenCalled());
    expect(screen.queryByRole("group", { name: "Example questions" })).toBeNull();
    await ask("Was the AcmeAir CPAP recalled?");
    await waitFor(() => expect(lastReply()).toHaveTextContent("AcmeAir"));
  });
});


describe("PMA lookups (answer data)", () => {
  it("shows the PMA and links its page", async () => {
    reply(pmaAnswer);
    renderPanel();
    await ask("What is P000001?");
    const page = await within(lastReply()).findByRole("link", { name: "Open the PMA page" });
    expect(page).toHaveAttribute("href", "/pma/P000001");
    expect(lastReply()).toHaveTextContent("does not mean a device is free of problems");
  });
});


describe("recall counts (answer data)", () => {
  it("shows the count and opens the recall finder with the same filters", async () => {
    reply(recallList);
    renderPanel();
    await ask("How many Class I recalls were there in 2025?");
    const finder = await within(lastReply()).findByRole("link", { name: "Open these recalls in the recall finder" });
    expect(finder).toHaveAttribute("href", "/recalls?class=I&year_from=2025&year_to=2025");
    expect(lastReply()).toHaveTextContent("1 Class I recall in 2025");
  });

  it("links a device's count to its page (the finder has no device filter)", async () => {
    reply(recallListDevice);
    renderPanel();
    await ask("Which SleepBox recalls were Class I?");
    const page = await within(lastReply()).findByRole("link", { name: "Open the device page" });
    expect(page).toHaveAttribute("href", "/device/device/dev%3Acpap");
    expect(within(lastReply()).queryByRole("link", { name: /recall finder/ })).toBeNull();
  });
});
