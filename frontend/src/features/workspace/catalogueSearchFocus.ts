/** Navigation state that asks the catalogue to focus its search once it renders, as the Ctrl+K shortcut does. */
export const focusCatalogueSearch = () => ({ focusCatalogueSearch: true });

export const wantsSearchFocus = (state: unknown) => typeof state === "object" && state !== null && "focusCatalogueSearch" in state;
