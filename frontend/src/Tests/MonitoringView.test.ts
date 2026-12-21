// @vitest-environment node
import { describe, expect, it } from "vitest";
import { chooseTab, monitoringNavigationKey, resetView } from "@/domain/monitoring/monitoringView";

const search = (query: string) => new URLSearchParams(query);

describe("monitoring URL contract", () => {
  it.each([
    ["resetView keeps unrelated keys and the selected source",
      () => resetView(search("service=s&tab=overview&keep=1"), "src", { service: "next", reading: undefined }),
      "keep=1&source=src&service=next"],
    ["resetView without a selection leaves an existing source alone",
      () => resetView(search("source=old&tab=overview&stream=s")), "source=old"],
    ["chooseTab keeps the evidence stream",
      () => chooseTab(search("service=s&stream=a"), "evidence"), "service=s&stream=a&tab=evidence"],
    ["chooseTab drops the stream elsewhere",
      () => chooseTab(search("service=s&stream=a"), "overview"), "service=s&tab=overview"],
    ["chooseTab sets a given stream",
      () => chooseTab(search("service=s"), "overview", "b"), "service=s&tab=overview&stream=b"],
  ])("%s", (_, transition, expected) => {
    expect(transition().toString()).toBe(expected);
  });

  it("never mutates its input", () => {
    const params = search("service=s&tab=overview");
    chooseTab(params, "evidence");
    expect(params.toString()).toBe("service=s&tab=overview");
  });

  it("names the remembered workspace URL per account", () => {
    expect(monitoringNavigationKey("u1")).toBe("monitoring:u1:url");
  });
});
