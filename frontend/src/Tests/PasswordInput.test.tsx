import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { PasswordInput } from "@/components/ui/password-input";

function Field({ initial = "" }: { initial?: string }) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <label htmlFor="pw">Password</label>
      <PasswordInput id="pw" value={value} onChange={(event) => setValue(event.target.value)} />
    </>
  );
}

const field = () => screen.getByLabelText("Password") as HTMLInputElement;
const dots = (container: HTMLElement) => [...container.querySelectorAll(".password-input__dot")];
const fresh = (container: HTMLElement) => dots(container).filter((dot) => !dot.hasAttribute("data-settled"));

describe("PasswordInput", () => {
  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(256);
  });

  it("stays a native password field and draws only a dot per character", () => {
    const { container } = render(<Field />);
    fireEvent.change(field(), { target: { value: "hunter22" } });

    expect(field().type).toBe("password");
    expect(dots(container)).toHaveLength(8);
    const overlay = container.querySelector(".password-input__dots");
    expect(overlay?.getAttribute("aria-hidden")).toBe("true");
    expect(overlay?.textContent).toBe("");
    expect(container.textContent).not.toContain("hunter22");
  });

  it("animates only the characters just typed, wherever the caret is", () => {
    const { container } = render(<Field initial="abcd" />);
    expect(fresh(container)).toHaveLength(0);

    const before = dots(container);
    fireEvent.change(field(), { target: { value: "abXYcd" } });

    const after = dots(container);
    expect(after).toHaveLength(6);
    expect(fresh(container)).toEqual([after[2], after[3]]);
    expect([after[0], after[1], after[4], after[5]]).toEqual(before);
  });

  it("removes the dots of deleted characters", () => {
    const { container } = render(<Field initial="abcdef" />);
    const before = dots(container);
    fireEvent.change(field(), { target: { value: "abef" } });

    expect(dots(container)).toEqual([before[0], before[1], before[4], before[5]]);
  });

  it("shows and hides the password with the eye button", () => {
    const { container } = render(<Field initial="secret" />);

    fireEvent.click(screen.getByRole("button", { name: "Show password" }));
    expect(field().type).toBe("text");
    expect(container.querySelector(".password-input")?.getAttribute("data-revealed")).toBe("true");

    fireEvent.click(screen.getByRole("button", { name: "Hide password" }));
    expect(field().type).toBe("password");
  });

  it("keeps the browser's own dots when the mask width cannot be measured", () => {
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockReturnValue(0);
    const { container } = render(<Field initial="secret" />);

    expect(container.querySelector(".password-input")?.getAttribute("data-mask")).toBe("native");
    expect(container.querySelector(".password-input__dots")).toBeNull();
  });
});
