import type { JsonValue } from "../../types/monitoring";

type FieldCondition = {
  field: string;
  equals?: Array<string | number | boolean | null> | null;
  not_equals?: Array<string | number | boolean | null> | null;
};

export type FieldDescriptor = {
  name: string;
  label: string;
  type:
    | "number"
    | "integer"
    | "boolean"
    | "string"
    | "enum"
    | "features"
    | "rename"
    | "number_pair"
    | "number_list"
    | "object"
    | "object_list";
  default?: JsonValue;
  required?: boolean;
  has_default?: boolean;
  minimum?: number | null;
  maximum?: number | null;
  exclusive_minimum?: number | null;
  exclusive_maximum?: number | null;
  options?: JsonValue[] | null;
  nullable?: boolean;
  description?: string;
  advanced?: boolean;
  shown_when?: FieldCondition | null;
  fields?: FieldDescriptor[];
  discriminator?: string | null;
  variants?: Record<string, FieldDescriptor[]> | null;
};
export type ParameterPath = (string | number)[];
export type ParameterIssue = { path: ParameterPath; message: string };
export type Parameters = Record<string, JsonValue>;
export type ControlProps = {
  field: FieldDescriptor;
  value: JsonValue | undefined;
  id: string;
  disabled?: boolean;
  invalid?: boolean;
  onChange: (value: JsonValue) => void;
};

export const hasDefault = (field: FieldDescriptor) => field.has_default ?? field.default !== undefined;

/** Whether a setting applies, given the value of the setting it depends on. A value
 * that is not known hides nothing. */
export function fieldApplies(field: FieldDescriptor, value: JsonValue | undefined) {
  const when = field.shown_when;
  if (!when || value === undefined) return true;
  const choice = value as string | number | boolean | null;
  return when.equals ? when.equals.includes(choice) : !when.not_equals?.includes(choice);
}

export const fieldDefaults = (fields: readonly FieldDescriptor[]): Parameters =>
  Object.fromEntries(fields.filter(hasDefault)
    .map(field => [field.name, structuredClone(field.default ?? null)]));

export const objectValue = (value: JsonValue | undefined): Parameters =>
  value && typeof value === "object" && !Array.isArray(value) ? value : {};

export function initialValue(field: FieldDescriptor): JsonValue {
  if (hasDefault(field) && field.default != null) return structuredClone(field.default);
  switch (field.type) {
    case "boolean": return false;
    case "enum": return field.options?.[0] ?? "";
    case "integer": case "number": return 0;
    case "number_pair": return [0, 1];
    case "number_list": case "object_list": case "features": return [];
    case "object": case "rename": return fieldDefaults(field.fields ?? []);
    case "string": return "";
  }
}
