/**
 * The lesson page's load fires its requests together (tunatale-ote1).
 */
import { describe, it, expect, vi, beforeEach } from "vitest";

vi.mock("#lib/api.js", () => ({
  api: { getCurriculum: vi.fn(), getLesson: vi.fn(), getLessonAudio: vi.fn() },
}));
vi.mock("#lib/languageOwner.js", () => ({ reloadInOwningLanguage: vi.fn() }));

import { api } from "#lib/api.js";
import { load } from "./+page";

const curriculum = { id: "cid-1", days: [] };
const lesson = { id: "l1", day: 1 };
const audio = { lesson_id: "l1", sections: [] };

beforeEach(() => vi.clearAllMocks());

describe("load fires the lesson's requests together (tunatale-ote1)", () => {
  // The audio request waited for curriculum + lesson to resolve: one more round
  // trip, plus the audio's own server time, on every lesson open (measured on the
  // box 2026-12-18: 0.6-1.1 s for a first open).
  it("asks for the audio before the curriculum and the lesson have answered", async () => {
    let answer: () => void = () => {};
    const gate = new Promise<void>((resolve) => (answer = resolve));
    vi.mocked(api.getCurriculum).mockImplementation(() => gate.then(() => curriculum) as never);
    vi.mocked(api.getLesson).mockImplementation(() => gate.then(() => lesson) as never);
    vi.mocked(api.getLessonAudio).mockResolvedValue(audio as never);

    const pending = load({ params: { curriculumId: "cid-1", lessonId: "l1" } } as never);
    await Promise.resolve();

    expect(api.getLessonAudio).toHaveBeenCalledWith("l1");
    answer();
    const result = (await pending) as { audio: unknown; lesson: unknown };
    expect(result.audio).toBe(audio);
    expect(result.lesson).toBe(lesson);
  });

  it("a failed audio request still opens the lesson, with no audio", async () => {
    vi.mocked(api.getCurriculum).mockResolvedValue(curriculum as never);
    vi.mocked(api.getLesson).mockResolvedValue(lesson as never);
    vi.mocked(api.getLessonAudio).mockRejectedValue(new Error("Not Found"));

    const result = (await load({ params: { curriculumId: "cid-1", lessonId: "l1" } } as never)) as {
      audio: unknown;
    };

    expect(result.audio).toBeNull();
  });

  it("a missing lesson is still a 404 while its audio request fails too", async () => {
    vi.mocked(api.getCurriculum).mockResolvedValue(curriculum as never);
    vi.mocked(api.getLesson).mockRejectedValue(new Error("Not Found"));
    vi.mocked(api.getLessonAudio).mockRejectedValue(new Error("Not Found"));

    await expect(
      load({ params: { curriculumId: "cid-1", lessonId: "l1" } } as never),
    ).rejects.toMatchObject({
      status: 404,
    });
  });
});
