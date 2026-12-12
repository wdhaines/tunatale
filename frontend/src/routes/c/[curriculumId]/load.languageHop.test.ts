/**
 * The three loaders under /c/[curriculumId] read a curriculum that lives in ONE
 * language's database. Opened while another language is active (a link from a
 * note, a bookmark, another device), the id 404s there. Each loader must hop to
 * the language that holds it, and 404 only when no language does.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";

const CURRICULUM = { id: "wolff-1", topic: "Wolff", language_code: "ceb" };
const LESSON = { id: "day-2", curriculum_id: "wolff-1", day: 2 };

vi.mock("#lib/api.js", async (importOriginal) => {
  const actual = await importOriginal<typeof import("#lib/api.js")>();
  return {
    ...actual,
    api: {
      // Held by ceb only: the active language (no header override) misses it.
      getCurriculum: vi.fn((id: string, code?: string) =>
        code === "ceb" && id === "wolff-1"
          ? Promise.resolve(CURRICULUM)
          : Promise.reject(new Error(`GET /api/curriculum/${id}: Not Found`)),
      ),
      getLanguages: vi.fn().mockResolvedValue({
        languages: [
          { code: "no", name: "Norwegian" },
          { code: "ceb", name: "Cebuano" },
        ],
        active: "no",
      }),
      getLesson: vi.fn().mockRejectedValue(new Error("Not Found")),
      getLessonAudio: vi.fn().mockRejectedValue(new Error("Not Found")),
    },
  };
});

import { api } from "#lib/api.js";
import { load as loadCurriculum } from "./+page";
import { load as loadPlan } from "./plan/+page";
import { load as loadLesson } from "./l/[lessonId]/+page";

type Loader = (event: never) => Promise<unknown>;
const LOADERS: [string, Loader][] = [
  ["curriculum page", loadCurriculum as Loader],
  ["plan page", loadPlan as Loader],
  ["lesson page", loadLesson as Loader],
];

function event(curriculumId: string): never {
  return { params: { curriculumId, lessonId: "day-2" } } as never;
}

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

describe.each(LOADERS)("%s loader, curriculum missing in the active language", (_name, load) => {
  it("switches to the language that holds it and reloads", async () => {
    void load(event("wolff-1"));

    await vi.waitFor(() => expect(reload).toHaveBeenCalledOnce());
    expect(localStorage.getItem("tt-language")).toBe("ceb");
  });

  it("404s, without reloading, when no language holds it", async () => {
    await expect(load(event("nowhere"))).rejects.toMatchObject({ status: 404 });

    expect(reload).not.toHaveBeenCalled();
    expect(localStorage.getItem("tt-language")).toBe("no");
  });
});

it("lesson loader asks no other language when the curriculum is found", async () => {
  vi.mocked(api.getCurriculum).mockResolvedValueOnce(CURRICULUM as never);
  vi.mocked(api.getLesson).mockResolvedValueOnce(LESSON as never);

  const result = await loadLesson(event("wolff-1"));

  expect(result).toMatchObject({ curriculum: CURRICULUM, lesson: LESSON });
  expect(api.getLanguages).not.toHaveBeenCalled();
  expect(reload).not.toHaveBeenCalled();
});
