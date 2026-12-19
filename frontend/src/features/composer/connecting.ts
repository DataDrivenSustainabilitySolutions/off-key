import { createContext } from "react";

/** While a wire is being drawn: why each port could not take it, null where it could, undefined where it does not apply. */
export type Connecting = { handle: (node: string, handle: string) => string | null | undefined };
export const ConnectingContext = createContext<Connecting | undefined>(undefined);

export const inHandle = (port: string) => `in:${port}`;
export const outHandle = (port: string) => `out:${port}`;
