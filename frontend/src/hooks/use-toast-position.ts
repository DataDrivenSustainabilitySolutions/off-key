import type { ToastPosition } from "react-hot-toast";

const DEFAULT_POSITION: ToastPosition = "top-right";

/** The place the app's toasts appear now. */
export const useToastPosition = (): ToastPosition => DEFAULT_POSITION;
