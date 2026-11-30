import { expect, test } from "@playwright/test";
import type { StorageStatus } from "../src/types/collection";
import { openPreferences as openSettings } from "./helpers/appearance";
import { expectDialogFits } from "./helpers/layout";

test.use({ locale: "en-US" });


test("changes appearance without replacing the workspace and follows the device preference", async ({ page }, testInfo) => {
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/sources");
  const search = page.getByRole("searchbox", { name: "Search catalogue", exact: true });
  await search.fill("settings keeps this search");
  // Keep a handle to the actual element to detect an accidental workspace remount.
  const originalSearch = await search.elementHandle();
  const location = page.url();
  const dialog = await openSettings(page);
  await expect(dialog.getByRole("button", { name: "Preferences", exact: true })).toHaveAttribute("aria-current", "page");
  await expect(dialog.getByText("Collection diagnostics", { exact: true })).toHaveCount(0);
  await expect(dialog.getByRole("radio")).toHaveCount(3);
  // The overlay is addressable but leaves the page's own address alone.
  await expect(page).toHaveURL(`${location}?settings=preferences`);

  for (const [label, value] of [["Dark", "dark"], ["Light", "light"]] as const) {
    await dialog.getByRole("radio", { name: label, exact: true }).check();
    await expect(page.locator("html")).toHaveClass(value);
    expect(await page.evaluate(() => localStorage.getItem("vite-ui-theme"))).toBe(value);
    await expectDialogFits(dialog);
    await dialog.screenshot({ path: testInfo.outputPath(`appearance-${value}.png`) });
  }

  await dialog.getByRole("radio", { name: "Light", exact: true }).focus();
  await page.keyboard.press("ArrowRight");
  await expect(dialog.getByRole("radio", { name: "Dark", exact: true })).toBeChecked();
  await page.keyboard.press("ArrowRight");
  await expect(dialog.getByRole("radio", { name: "Follow system", exact: true })).toBeChecked();
  await expect(page.locator("html")).toHaveClass("light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(page.locator("html")).toHaveClass("dark");
  await dialog.getByRole("radio", { name: "Dark", exact: true }).check();
  await page.emulateMedia({ colorScheme: "light" });
  await expect(page.locator("html")).toHaveClass("dark");

  // Tab and Shift+Tab stay in the modal while its workspace is inert.
  await dialog.getByRole("button", { name: "Close settings" }).focus();
  await page.keyboard.press("Tab");
  await expect(dialog.getByRole("button", { name: "Account", exact: true })).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(dialog.getByRole("button", { name: "Close settings" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Account menu", exact: true })).toBeFocused();
  await expect(search).toHaveValue("settings keeps this search");
  expect(await originalSearch!.evaluate(element => element.isConnected)).toBe(true);
  await expect(page).toHaveURL(location);
  await expect(page.getByRole("complementary", { name: "Sidebar", exact: true }).getByRole("button", { name: "Theme", exact: true })).toHaveCount(0);

  await page.reload();
  await expect(page.locator("html")).toHaveClass("dark");
  const reopened = await openSettings(page);
  await expect(reopened.getByRole("radio", { name: "Dark", exact: true })).toBeChecked();
  await reopened.getByRole("radio", { name: "Follow system", exact: true }).check();
  await reopened.getByRole("button", { name: "Close settings" }).click();
  await page.reload();
  await expect(page.locator("html")).toHaveClass("light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(page.locator("html")).toHaveClass("dark");
  await originalSearch!.dispose();
});

test("keeps settings usable on small screens and across workspaces", async ({ page }, testInfo) => {
  for (const [path, width, height] of [["/", 320, 568], ["/anomalies", 390, 844], ["/sources", 844, 390]] as const) {
    await page.setViewportSize({ width, height });
    await page.goto(path);
    const location = page.url();
    const dialog = await openSettings(page);
    await expectDialogFits(dialog);
    await dialog.getByRole("radio", { name: "Light", exact: true }).check();
    await dialog.getByRole("radio", { name: "Follow system", exact: true }).check();
    await dialog.getByRole("radio", { name: "Follow system", exact: true }).scrollIntoViewIfNeeded();
    await expect(dialog.getByRole("button", { name: "Close settings" })).toBeInViewport();
    await expectDialogFits(dialog);
    await dialog.screenshot({ path: testInfo.outputPath(`appearance-${width}x${height}.png`) });
    // Phones get a full-screen sheet, so only the landscape window has a backdrop to click.
    if (width > 680) await page.mouse.click(2, 2);
    else await dialog.getByRole("button", { name: "Close settings" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page).toHaveURL(location);
  }
});

test("shows real system diagnostics above the current page and keeps old links working", async ({ page }) => {
  await page.goto("/anomalies");
  await page.getByRole("button", { name: "Account menu", exact: true }).click();
  const storageReady = page.waitForResponse(response => new URL(response.url()).pathname === "/api/v1/storage");
  const healthReady = page.waitForResponse(response => new URL(response.url()).pathname === "/api/v1/recording/health");
  await page.getByRole("menuitem", { name: "Settings", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Settings", exact: true });
  await dialog.getByRole("button", { name: "System status", exact: true }).click();
  await expect(page).toHaveURL(/\/anomalies\?settings=status$/);
  await expect(dialog.getByRole("heading", { name: "System status", exact: true, level: 2 })).toBeVisible();
  const storageResponse = await storageReady;
  const healthResponse = await healthReady;
  expect(storageResponse.ok(), await storageResponse.text()).toBe(true);
  expect(healthResponse.ok(), await healthResponse.text()).toBe(true);
  const status = await storageResponse.json() as StorageStatus;
  const gb = status.database_size_bytes >= 1_000_000_000;
  const size = (status.database_size_bytes / (gb ? 1_000_000_000 : 1_000_000))
    .toLocaleString("en-US", { maximumFractionDigits: 1 });
  await expect(dialog.getByText(`${size} ${gb ? "GB" : "MB"}`, { exact: true })).toBeVisible();
  await expect(dialog.getByRole("heading", { name: "Collection diagnostics", exact: true })).toBeVisible();
  await expect(dialog.getByRole("heading", { name: "Storage and retention", exact: true })).toBeVisible();
  const technicalDetails = dialog.locator("details").filter({ hasText: "Technical details" });
  await expect(technicalDetails).toHaveJSProperty("open", false);
  await technicalDetails.locator("summary").click();
  await expect(technicalDetails).toHaveJSProperty("open", true);
  await expect(technicalDetails.getByText(/Since worker start/)).toBeVisible();

  const nextHealth = page.waitForResponse(response => new URL(response.url()).pathname === "/api/v1/recording/health");
  expect((await nextHealth).ok()).toBe(true);
  const nextStorage = page.waitForResponse(response => new URL(response.url()).pathname === "/api/v1/storage");
  await dialog.getByRole("button", { name: "Refresh storage", exact: true }).click();
  expect((await nextStorage).ok()).toBe(true);

  // Switching sections replaces the address, so one Back returns to Reporting.
  await dialog.getByRole("button", { name: "Preferences", exact: true }).click();
  await expect(dialog.getByRole("heading", { name: "Appearance", exact: true, level: 2 })).toBeVisible();
  await expect(page).toHaveURL(/\/anomalies\?settings=preferences$/);
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  await expect(page).toHaveURL(/\/anomalies$/);
  await expect(page.getByRole("heading", { name: "Reporting", exact: true })).toBeVisible();

  for (const path of ["/system/status", "/account/settings"]) {
    await page.goto(path);
    await expect(page).toHaveURL(/\/\?settings=status$/);
    await expect(dialog.getByRole("heading", { name: "System status", exact: true, level: 2 })).toBeVisible();
  }
});
