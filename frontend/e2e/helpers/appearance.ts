import { expect, type Page } from "@playwright/test";

/** The account menu sits in the sidebar footer; a hidden sidebar or a closed phone drawer is opened first. */
async function openAccountMenu(page: Page) {
  const menu = page.getByRole("button", { name: "Account menu", exact: true })
    .and(page.locator(":not([inert] *)"));
  const showSidebar = page.getByRole("button", { name: "Show sidebar", exact: true });
  // Resolve the available entry point at click time: session loading and viewport
  // changes can replace it after an immediate isVisible() check.
  await menu.or(showSidebar).filter({ visible: true }).click();
  const settings = page.getByRole("menuitem", { name: "Settings", exact: true });
  await expect(settings.or(menu).filter({ visible: true }).first()).toBeVisible();
  if (!await settings.isVisible()) await menu.click();
  await expect(settings).toBeVisible();
}

/** Opens Settings from the account menu, where Preferences comes first, and returns the overlay. */
export async function openPreferences(page: Page) {
  await openAccountMenu(page);
  await page.getByRole("menuitem", { name: "Settings", exact: true }).click();
  return page.getByRole("dialog", { name: "Settings", exact: true });
}

/** Opens the catalogue section of Settings and returns the overlay. */
export async function openCatalogueSettings(page: Page) {
  const settings = await openPreferences(page);
  await settings.getByRole("button", { name: "Catalogue", exact: true }).click();
  return settings;
}

export async function setAppearance(page: Page, theme: "Light" | "Dark" | "Follow system") {
  const settings = await openPreferences(page);
  await settings.getByRole("radio", { name: theme, exact: true }).check();
  await settings.getByRole("button", { name: "Close settings", exact: true }).click();
  await expect(settings).toHaveCount(0);
}
