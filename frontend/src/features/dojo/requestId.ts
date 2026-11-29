/**
 * One request id per form content, so sending the same form again after a lost
 * answer returns the dataset the first attempt made instead of a second copy.
 */
export function requestIds() {
  let attempt: { form: string; id: string } | null = null;
  return {
    forForm: (form: unknown): string => {
      const key = JSON.stringify(form);
      if (attempt?.form !== key) attempt = { form: key, id: crypto.randomUUID() };
      return attempt.id;
    },
    forget: () => { attempt = null; },
  };
}
