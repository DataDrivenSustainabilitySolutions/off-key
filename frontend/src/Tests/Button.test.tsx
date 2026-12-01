import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Popover, PopoverTrigger } from "@/components/ui/popover";

describe("Button", () => {
  it("keeps its button styling hook when a menu or popover trigger wraps it", () => {
    render(<>
      <DropdownMenu><DropdownMenuTrigger asChild><Button>Add</Button></DropdownMenuTrigger></DropdownMenu>
      <Popover><PopoverTrigger asChild><Button variant="outline">Pick a date</Button></PopoverTrigger></Popover>
    </>);
    expect(screen.getByRole("button", { name: "Add" }).getAttribute("data-slot")).toBe("button");
    expect(screen.getByRole("button", { name: "Pick a date" }).getAttribute("data-slot")).toBe("button");
  });
});
