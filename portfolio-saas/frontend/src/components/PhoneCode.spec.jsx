import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api.js", () => ({
  auth: { tokens: null },
  login: vi.fn(),
  me: vi.fn(),
  phoneSignIn: vi.fn(),
  register: vi.fn(),
  registrationStatus: vi.fn(),
  requestPasswordReset: vi.fn(),
  requestPhoneCode: vi.fn(),
  resendConfirmation: vi.fn(),
  sessionExpiry: { set: vi.fn() },
}));

const { default: Auth } = await import("./Auth.jsx");
const { isMobile, onlyDigits, showPhone } = await import("./PhoneCode.jsx");
const api = await import("../api.js");

afterEach(() => {
  cleanup();
});

beforeEach(() => {
  vi.clearAllMocks();
  api.registrationStatus.mockResolvedValue({
    registration_open: true, self_service_reset: true, phone_sign_in: true, phone_sign_up_open: true,
  });
  api.requestPhoneCode.mockResolvedValue({ resend_in: 60 });
});

const refusal = (reason, status = 400) => Object.assign(new Error("server words"), { reason, status });
const type = (testId, value) => fireEvent.change(screen.getByTestId(testId), { target: { value } });

async function open(onAuthed = () => {}) {
  render(<MemoryRouter><Auth onAuthed={onAuthed} /></MemoryRouter>);
  await screen.findByTestId("auth-phone-number");
}

async function toCode(onAuthed) {
  await open(onAuthed);
  type("auth-phone-number", "۰۹۱۲۱۲۳۴۵۶۷");
  fireEvent.click(screen.getByTestId("auth-phone-submit"));
  await screen.findByTestId("auth-phone-code");
}

describe("numbers and codes as people type them", () => {
  it("accepts every written form and nothing else", () => {
    for (const ok of ["09121234567", "+98 912 123 4567", "00989121234567", "۰۹۱۲۱۲۳۴۵۶۷"]) expect(isMobile(ok)).toBe(true);
    for (const bad of ["", "0912", "02112345678", "091212345678"]) expect(isMobile(bad)).toBe(false);
    expect(showPhone("+989121234567")).toContain("0912 123 4567");
    expect(onlyDigits("کد شما: ۱۲۳۴۵۶")).toBe("123456");
  });
});

describe("phone sign-in", () => {
  it("shows the email card, unchanged, while the server has it off", async () => {
    api.registrationStatus.mockResolvedValue({ registration_open: true, phone_sign_in: false });
    render(<MemoryRouter><Auth onAuthed={() => {}} /></MemoryRouter>);
    await screen.findByTestId("auth-toggle-register");
    expect(screen.getByTestId("auth-email-input")).toBeInTheDocument();
    expect(screen.queryByTestId("auth-use-phone")).toBeNull();
  });

  it("signs in from a pasted message, without a second click", async () => {
    api.phoneSignIn.mockResolvedValue({ access: "a", session_expires_at: "x" });
    api.me.mockResolvedValue({ id: 1 });
    const onAuthed = vi.fn();
    await toCode(onAuthed);
    expect(screen.getByTestId("auth-phone-code")).toHaveAttribute("autocomplete", "one-time-code");
    type("auth-phone-code", "Your code: 123456");
    await waitFor(() => expect(onAuthed).toHaveBeenCalledWith({ id: 1 }));
    expect(api.phoneSignIn).toHaveBeenCalledTimes(1);
    expect(api.phoneSignIn).toHaveBeenCalledWith("۰۹۱۲۱۲۳۴۵۶۷", "123456");
  });

  it.each([
    [refusal("code_wrong"), /not right/, "123456"],
    [refusal("code_expired"), /has expired/, ""],
    [refusal("code_too_many_tries"), /Too many wrong codes/, ""],
    [refusal(undefined, 500), /temporarily unavailable/, "123456"],
    [new Error("Could not reach the server."), /temporarily unavailable/, "123456"],
    [refusal(undefined, 429), /from this connection/, "123456"],
  ])("explains a refusal (%#)", async (err, words, left) => {
    api.phoneSignIn.mockRejectedValue(err);
    await toCode();
    type("auth-phone-code", "123456");
    expect(await screen.findByTestId("auth-phone-error")).toHaveTextContent(words);
    expect(screen.getByTestId("auth-phone-code")).toHaveValue(left);
  });

  it("offers a new code only when the wait is over", async () => {
    await toCode();
    expect(screen.queryByTestId("auth-phone-resend")).toBeNull();
    cleanup();
    api.requestPhoneCode.mockResolvedValue({ resend_in: 1 });
    await toCode();
    const again = await screen.findByTestId("auth-phone-resend", {}, { timeout: 3000 });
    await act(async () => { fireEvent.click(again); });
    expect(api.requestPhoneCode).toHaveBeenCalledTimes(3);
  });

  it("keeps email and password one click away", async () => {
    await open();
    expect(screen.getByTestId("auth-phone-email-hint")).toHaveTextContent("Sign in with email first");
    fireEvent.click(screen.getByTestId("auth-use-email"));
    expect(screen.getByTestId("auth-email-input")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("auth-use-phone"));
    expect(screen.getByTestId("auth-phone-number")).toBeInTheDocument();
  });
});
