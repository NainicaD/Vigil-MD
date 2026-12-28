import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RecoveryCodeSaver } from "./RecoveryCodeSaver";

const saveBlob = vi.fn();
vi.mock("../api/export", () => ({ saveBlob: (...a: unknown[]) => saveBlob(...a) }));

const CODE = "7KQ2-M9XD-4TRP-WB6H";

function show(onDone = vi.fn()) {
  render(<RecoveryCodeSaver code={CODE} username="emma" heading="h1" intro="Your account has been created." doneLabel="Continue" onDone={onDone} />);
  return onDone;
}

beforeEach(() => saveBlob.mockReset());
afterEach(() => vi.unstubAllGlobals());

describe("RecoveryCodeSaver", () => {
  it("shows the code once with what it is for, and focuses the heading", () => {
    show();
    expect(screen.getByRole("heading", { level: 1, name: "Save your recovery code" })).toHaveFocus();
    expect(screen.getByLabelText("Your recovery code")).toHaveTextContent(CODE);
    expect(screen.getByText("Your account has been created.")).toBeInTheDocument();
    expect(screen.getByText(/only way back into your account/i)).toBeInTheDocument();
    expect(screen.getByText(/we show it only now/i)).toBeInTheDocument();
    expect(screen.getByText(/each code works once/i)).toBeInTheDocument();
  });

  it("goes on only after the user says the code is saved", async () => {
    const onDone = show();
    const go = screen.getByRole("button", { name: "Continue" });
    expect(go).toBeDisabled();
    await userEvent.click(go);
    expect(onDone).not.toHaveBeenCalled();
    await userEvent.click(screen.getByLabelText(/i have saved my recovery code/i));
    await userEvent.click(go);
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("copies the code, and says so when copying is not possible", async () => {
    const writeText = vi.fn().mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error("denied"));
    vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
    show();
    await userEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith(CODE);
    expect(await screen.findByText(/copied/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(await screen.findByText(/couldn't copy/i)).toBeInTheDocument();
  });

  it("downloads a text file with the username, the code and how to use it", async () => {
    show();
    await userEvent.click(screen.getByRole("button", { name: /download/i }));
    expect(saveBlob).toHaveBeenCalledTimes(1);
    const [blob, name] = saveBlob.mock.calls[0] as [Blob, string];
    expect(name).toBe("vigil-md-recovery-code.txt");
    const text = await blob.text();
    expect(text).toContain("Username: emma");
    expect(text).toContain(`Recovery code: ${CODE}`);
    expect(text).toContain("Forgot password?");
  });

  it("keeps the code out of the browser's storage", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    show();
    await userEvent.click(screen.getByLabelText(/i have saved my recovery code/i));
    expect(setItem).not.toHaveBeenCalled();
    setItem.mockRestore();
  });
});
