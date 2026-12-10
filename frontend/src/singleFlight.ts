import { useState } from "react";

/**
 * F-18: a double-click fires both clicks before React re-renders the button as disabled, so `disabled={isPending}`
 * alone lets two requests through. This runs one action at a time and drops clicks until it settles.
 */
export function singleFlight() {
  let running = false;
  return (run: () => Promise<unknown>) => {
    if (running) return;
    running = true;
    run().catch(() => undefined).finally(() => { running = false; }); // errors are shown by the mutation's onError
  };
}

export const useSingleFlight = () => useState(singleFlight)[0];
