/**
 * A review session lives in ONE language's database. Opened while another
 * language is active, its id 404s there; the loader must hop to the language
 * that holds it, and 404 only when no language does. The curriculum loaders'
 * twin of this file is routes/c/[curriculumId]/load.languageHop.test.ts.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const SESSION = { id: "a-visitor-c874abbd", title: "A visitor", language_code: "ceb" };

vi.mock("#lib/api.js", async (importOriginal) => {
  const actual = await importOriginal<typeof import("#lib/api.js")>();
  return {
    ...actual,
    api: {
      // Held by ceb only: the active language (no header override) misses it.
      getReviewSession: vi.fn((id: string, code?: string) =>
        code === "ceb" && id === SESSION.id
          ? Promise.resolve(SESSION)
          : Promise.reject(new Error(`GET /api/review-sessions/${id}: Not Found`)),
      ),
      getLanguages: vi.fn().mockResolvedValue({
        languages: [
          { code: "no", name: "Norwegian" },
          { code: "ceb", name: "Cebuano" },
        ],
        active: "no",
      }),
      getLessonAudio: vi.fn().mockRejectedValue(new Error("Not Found")),
    },
  };
});

import { load } from "./+page";

const event = (sessionId: string) => ({ params: { sessionId } }) as never;

let reload: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.setItem("tt-language", "no");
  reload = vi.fn();
  vi.stubGlobal("location", { reload });
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("review-session loader, session missing in the active language", () => {
  it("switches to the language that holds it and reloads", async () => {
    void load(event(SESSION.id));

    await vi.waitFor(() => expect(reload).toHaveBeenCalledOnce());
    expect(localStorage.getItem("tt-language")).toBe("ceb");
  });

  it("404s, without reloading, when no language holds it", async () => {
    await expect(load(event("nowhere"))).rejects.toMatchObject({ status: 404 });

    expect(reload).not.toHaveBeenCalled();
    expect(localStorage.getItem("tt-language")).toBe("no");
  });
});
