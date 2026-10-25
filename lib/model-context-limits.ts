/**
 * Maximum **input** tokens per model: the context window less any output the provider
 * reserves. Tune these when vendors change limits for your exact model ids.
 * Unknown models fall back to `DEFAULT_CONTEXT_WINDOW_TOKENS`.
 */
export const DEFAULT_CONTEXT_WINDOW_TOKENS = 128_000

// Each value is the most INPUT the provider accepts, so a prompt under it never fails for
// size. Every allowlisted model takes ~1M, so the whole combined library fits each one
// (SCRUM-2014). Checked 2026-10-25 against the vendors' APIs.
export const MODEL_CONTEXT_WINDOW_TOKENS: Record<string, number> = {
  // Anthropic — Models API max_input_tokens; no beta header needed.
  "claude-opus-4-7": 1_000_000,
  "claude-sonnet-4-6": 1_000_000,
  // OpenAI — 1.05M window minus 128k reserved for output; the API rejects more with
  // "Input tokens exceed the configured limit of 922000 tokens". Input over 272k bills at
  // 2x input / 1.5x output.
  "gpt-5.5": 922_000,
  // Gemini — Models API inputTokenLimit.
  "gemini-3.1-flash-lite": 1_048_576,
  "gemini-3.1-pro-preview": 1_048_576,
}

export function contextWindowTokensForModel(modelId: string): number {
  return MODEL_CONTEXT_WINDOW_TOKENS[modelId] ?? DEFAULT_CONTEXT_WINDOW_TOKENS
}
