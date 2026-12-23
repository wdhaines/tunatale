/**
 * Tests for ImageEditModal component.
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, fireEvent, waitFor } from "@testing-library/svelte";
import { makeSRSItemDetail } from "../../test/factories";

vi.mock("#lib/api.js", () => ({
  api: {
    fetchImageCandidates: vi.fn(),
    fetchLangeekCandidates: vi.fn(),
    setItemImageFromUrl: vi.fn(),
    uploadItemImage: vi.fn(),
    removeItemImage: vi.fn(),
    getPictureBand: vi.fn().mockResolvedValue({ line: null, suggestions: [], adaptable: false }),
  },
}));

import { api } from "#lib/api.js";
import type { ImageItemResponse } from "#lib/api.js";
import ImageEditModal from "./ImageEditModal.svelte";

function imageResp(
  id: number,
  image_url: string | null = "http://x/new.jpg",
  shared_with: ImageItemResponse["shared_with"] = null,
  production_suspended: ImageItemResponse["production_suspended"] = null,
): ImageItemResponse {
  return {
    id,
    text: "vann",
    translation: "water",
    card_type: "vocab",
    image_url,
    shared_with,
    production_suspended,
  };
}

/** The 409 the API client throws when another card shows the picture (tunatale-fau0.5). */
function pictureShown(shared_with: { id: number; text: string }) {
  return Object.assign(new Error("PUT /api/srs/items/1/image/upload: [object Object]"), {
    status: 409,
    detail: { code: "picture_shown", shared_with },
  });
}

const mockFetchCandidates = vi.mocked(api.fetchImageCandidates);
const mockFetchLangeek = vi.mocked(api.fetchLangeekCandidates);
const mockSetFromUrl = vi.mocked(api.setItemImageFromUrl);
const mockUpload = vi.mocked(api.uploadItemImage);
const mockRemove = vi.mocked(api.removeItemImage);

describe("ImageEditModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockFetchCandidates.mockResolvedValue({
      query: "",
      status: "ok",
      candidates: [],
    });
    mockFetchLangeek.mockResolvedValue({ term: "", status: "disabled", senses: [] });
  });

  it("renders current image when item.image_url is set", () => {
    const item = makeSRSItemDetail({ id: 1, text: "banka", image_url: "/api/media/banka.jpg" });
    const { getByAltText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    expect(getByAltText("banka")).toBeTruthy();
  });

  it("offers a sentence band only where there is a picture to put it under", () => {
    const props = { onclose: vi.fn(), onupdated: vi.fn() };
    const withPicture = render(ImageEditModal, {
      props: { ...props, item: makeSRSItemDetail({ image_url: "/api/media/banka.jpg" }) },
    });
    expect(withPicture.queryByLabelText("Line under the picture")).toBeTruthy();
    withPicture.unmount();
    const without = render(ImageEditModal, {
      props: { ...props, item: makeSRSItemDetail({ image_url: null }) },
    });
    expect(without.queryByLabelText("Line under the picture")).toBeNull();
  });

  it("shows 'No image' when item.image_url is null", () => {
    const item = makeSRSItemDetail({ id: 1, text: "banka", image_url: null });
    const { getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    expect(getByText("No image")).toBeTruthy();
  });

  it("remove button calls api.removeItemImage then onupdated", async () => {
    const onupdated = vi.fn();
    const item = makeSRSItemDetail({ id: 5, text: "kava", image_url: "/img/kava.jpg" });
    mockRemove.mockResolvedValue(makeSRSItemDetail({ id: 5, image_url: null }));

    const { getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated },
    });
    await fireEvent.click(getByText("Remove"));
    await waitFor(() => {
      expect(mockRemove).toHaveBeenCalledWith(5);
      expect(onupdated).toHaveBeenCalled();
    });
  });

  it("paste URL + Set calls api.setItemImageFromUrl then onupdated", async () => {
    const onupdated = vi.fn();
    const item = makeSRSItemDetail({ id: 3 });
    mockSetFromUrl.mockResolvedValue(imageResp(3, "http://x/new.jpg"));

    const { getByPlaceholderText, getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated },
    });
    const input = getByPlaceholderText(/https:\/\/example\.com/);
    await fireEvent.input(input, { target: { value: "http://x/new.jpg" } });
    await fireEvent.click(getByText("Set"));

    await waitFor(() => {
      expect(mockSetFromUrl).toHaveBeenCalledWith(3, "http://x/new.jpg", false);
      expect(onupdated).toHaveBeenCalled();
    });
  });

  it("Escape key calls onclose", async () => {
    const onclose = vi.fn();
    const item = makeSRSItemDetail({ id: 1 });
    const { container } = render(ImageEditModal, {
      props: { item, onclose, onupdated: vi.fn() },
    });
    const backdrop = container.querySelector(".backdrop")!;
    await fireEvent.keyDown(backdrop, { key: "Escape" });
    expect(onclose).toHaveBeenCalled();
  });

  it("backdrop click calls onclose", async () => {
    const onclose = vi.fn();
    const item = makeSRSItemDetail({ id: 1 });
    const { container } = render(ImageEditModal, {
      props: { item, onclose, onupdated: vi.fn() },
    });
    const backdrop = container.querySelector(".backdrop")!;
    await fireEvent.click(backdrop);
    expect(onclose).toHaveBeenCalled();
  });

  it("fetches candidates on mount", () => {
    const item = makeSRSItemDetail({ id: 7 });
    render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    expect(mockFetchCandidates).toHaveBeenCalledWith(7, undefined);
  });

  it("does not re-fetch candidates on every keystroke (mount effect must not track the query)", async () => {
    const item = makeSRSItemDetail({ id: 7, image_url: null });
    const { getByPlaceholderText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    // Mount fetches exactly once.
    await waitFor(() => expect(mockFetchCandidates).toHaveBeenCalledTimes(1));

    // Typing must NOT trigger further fetches. The bug: the mount $effect read
    // candidateQuery synchronously, so it re-ran — one Pixabay call per char,
    // racing the manual Search button and burning the rate limit.
    const input = getByPlaceholderText("Search query");
    await fireEvent.input(input, { target: { value: "c" } });
    await fireEvent.input(input, { target: { value: "co" } });
    await fireEvent.input(input, { target: { value: "cof" } });
    // Let any (wrongly-scheduled) reactive effect flush.
    await new Promise((r) => setTimeout(r, 0));

    expect(mockFetchCandidates).toHaveBeenCalledTimes(1);
  });

  it("hides candidates section when fetch returns 409 (no key)", async () => {
    mockFetchCandidates.mockRejectedValue(
      new Error("POST /api/srs/items/1/image/candidates: HTTP 409"),
    );
    const item = makeSRSItemDetail({ id: 1 });
    const { queryByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await waitFor(() => {
      expect(queryByText("Pixabay photos")).toBeNull();
    });
  });

  it("shows candidate grid when candidates returned", async () => {
    mockFetchCandidates.mockResolvedValue({
      query: "water",
      status: "ok",
      candidates: [
        {
          preview_url: "http://x/a.jpg",
          webformat_url: "http://x/b.jpg",
          tags: "water",
          width: 100,
          height: 100,
          likes: 5,
        },
      ],
    });
    const item = makeSRSItemDetail({ id: 2 });
    const { getByRole } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await waitFor(() => {
      const imgs = getByRole("img", { name: "water" });
      expect(imgs).toBeTruthy();
    });
  });

  it("click candidate calls api.setItemImageFromUrl then onupdated", async () => {
    const onupdated = vi.fn();
    mockFetchCandidates.mockResolvedValue({
      query: "water",
      status: "ok",
      candidates: [
        {
          preview_url: "http://x/a.jpg",
          webformat_url: "http://x/b.jpg",
          tags: "water",
          width: 100,
          height: 100,
          likes: 5,
        },
      ],
    });
    mockSetFromUrl.mockResolvedValue(imageResp(3, "http://x/b.jpg"));
    const item = makeSRSItemDetail({ id: 3 });
    const { getByRole } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated },
    });
    const img = await waitFor(() => getByRole("img", { name: "water" }));
    await fireEvent.click(img.closest("button")!);
    await waitFor(() => {
      expect(mockSetFromUrl).toHaveBeenCalledWith(3, "http://x/b.jpg", false);
      expect(onupdated).toHaveBeenCalled();
    });
  });

  it("shows error state on API failure", async () => {
    mockSetFromUrl.mockRejectedValue(new Error("network boom"));
    const item = makeSRSItemDetail({ id: 4 });
    const { getByPlaceholderText, getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const input = getByPlaceholderText(/https:\/\/example\.com/);
    await fireEvent.input(input, { target: { value: "http://x/fail.jpg" } });
    await fireEvent.click(getByText("Set"));
    expect(await getByText("network boom")).toBeTruthy();
  });

  it("shows a non-Error paste rejection as text", async () => {
    mockSetFromUrl.mockRejectedValue("string paste error");
    const item = makeSRSItemDetail({ id: 4 });
    const { getByPlaceholderText, getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const input = getByPlaceholderText(/https:\/\/example\.com/);
    await fireEvent.input(input, { target: { value: "http://x/fail.jpg" } });
    await fireEvent.click(getByText("Set"));
    expect(await waitFor(() => getByText("string paste error"))).toBeTruthy();
  });

  it("shows rate-limited message when response status is rate_limited", async () => {
    mockFetchCandidates.mockResolvedValue({
      query: "water",
      status: "rate_limited",
      candidates: [],
    });
    const item = makeSRSItemDetail({ id: 1 });
    const { getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await waitFor(() => {
      expect(getByText("Rate limited — try again shortly")).toBeTruthy();
    });
  });

  it("shows pixabay unavailable message when response status is api_error", async () => {
    mockFetchCandidates.mockResolvedValue({
      query: "water",
      status: "api_error",
      candidates: [],
    });
    const item = makeSRSItemDetail({ id: 1 });
    const { getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await waitFor(() => {
      expect(getByText("Pixabay unavailable — try again shortly")).toBeTruthy();
    });
  });

  it("shows generic error for non-409/429 candidate fetch failure", async () => {
    mockFetchCandidates.mockRejectedValue("network down");
    const item = makeSRSItemDetail({ id: 1 });
    const { getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await waitFor(() => {
      expect(getByText("network down")).toBeTruthy();
    });
  });

  it("shows default error message for empty candidate error", async () => {
    mockFetchCandidates.mockRejectedValue("");
    const item = makeSRSItemDetail({ id: 1 });
    const { getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await waitFor(() => {
      expect(getByText("Failed to fetch candidates")).toBeTruthy();
    });
  });

  it("file upload calls api.uploadItemImage then onupdated", async () => {
    const onupdated = vi.fn();
    mockUpload.mockResolvedValue(imageResp(1, "http://x/uploaded.jpg"));
    const item = makeSRSItemDetail({ id: 1 });
    const { container } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated },
    });
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["dummy"], "photo.jpg", { type: "image/jpeg" });
    Object.defineProperty(fileInput, "files", { value: [file] });
    await fireEvent.change(fileInput);
    await waitFor(() => {
      expect(mockUpload).toHaveBeenCalledWith(1, file, false);
      expect(onupdated).toHaveBeenCalled();
    });
  });

  it("selectCandidate shows non-Error rejection as string", async () => {
    mockFetchCandidates.mockResolvedValue({
      query: "",
      status: "ok",
      candidates: [
        {
          preview_url: "http://x/a.jpg",
          webformat_url: "http://x/b.jpg",
          tags: "water",
          width: 100,
          height: 100,
          likes: 5,
        },
      ],
    });
    mockSetFromUrl.mockRejectedValue("string set error");
    const item = makeSRSItemDetail({ id: 1 });
    const { getByRole, getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const img = await waitFor(() => getByRole("img", { name: "water" }));
    await fireEvent.click(img.closest("button")!);
    expect(await getByText("string set error")).toBeTruthy();
  });

  it("removeImage shows non-Error rejection as string", async () => {
    const item = makeSRSItemDetail({ id: 5, text: "kava", image_url: "/img/kava.jpg" });
    mockRemove.mockRejectedValue("string remove error");
    const { getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await fireEvent.click(getByText("Remove"));
    expect(await getByText("string remove error")).toBeTruthy();
  });

  it("Enter key in search input triggers loadCandidates", async () => {
    const item = makeSRSItemDetail({ id: 1 });
    const { getByPlaceholderText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const input = getByPlaceholderText("Search query");
    mockFetchCandidates.mockClear();
    await fireEvent.keyDown(input, { key: "Enter" });
    expect(mockFetchCandidates).toHaveBeenCalled();
  });

  it("Enter key in paste URL input triggers setFromPaste", async () => {
    const item = makeSRSItemDetail({ id: 1 });
    mockSetFromUrl.mockResolvedValue(imageResp(1, "http://x/new.jpg"));
    const { getByPlaceholderText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const input = getByPlaceholderText(/https:\/\/example\.com/);
    await fireEvent.input(input, { target: { value: "http://x/new.jpg" } });
    await fireEvent.keyDown(input, { key: "Enter" });
    expect(mockSetFromUrl).toHaveBeenCalled();
  });

  it("modal click does not close (stopPropagation)", async () => {
    const onclose = vi.fn();
    const item = makeSRSItemDetail({ id: 1 });
    const { container } = render(ImageEditModal, {
      props: { item, onclose, onupdated: vi.fn() },
    });
    const modal = container.querySelector(".modal")!;
    await fireEvent.click(modal);
    expect(onclose).not.toHaveBeenCalled();
  });

  it("selectCandidate shows Error.message on rejection", async () => {
    mockFetchCandidates.mockResolvedValue({
      query: "",
      status: "ok",
      candidates: [
        {
          preview_url: "http://x/a.jpg",
          webformat_url: "http://x/b.jpg",
          tags: "water",
          width: 100,
          height: 100,
          likes: 5,
        },
      ],
    });
    mockSetFromUrl.mockRejectedValue(new Error("bad url"));
    const item = makeSRSItemDetail({ id: 1 });
    const { getByRole, getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const img = await waitFor(() => getByRole("img", { name: "water" }));
    await fireEvent.click(img.closest("button")!);
    expect(await getByText("bad url")).toBeTruthy();
  });

  it("removeImage shows Error.message on rejection", async () => {
    const item = makeSRSItemDetail({ id: 5, text: "kava", image_url: "/img/kava.jpg" });
    mockRemove.mockRejectedValue(new Error("delete failed"));
    const { getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await fireEvent.click(getByText("Remove"));
    expect(await getByText("delete failed")).toBeTruthy();
  });

  it("file upload shows error on rejection", async () => {
    mockUpload.mockRejectedValue(new Error("upload failed"));
    const item = makeSRSItemDetail({ id: 1 });
    const { container, getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["dummy"], "photo.jpg", { type: "image/jpeg" });
    Object.defineProperty(fileInput, "files", { value: [file] });
    await fireEvent.change(fileInput);
    expect(await getByText("upload failed")).toBeTruthy();
  });

  it("file upload shows a non-Error rejection as text", async () => {
    mockUpload.mockRejectedValue("string upload error");
    const item = makeSRSItemDetail({ id: 1 });
    const { container, getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = new File(["dummy"], "photo.jpg", { type: "image/jpeg" });
    Object.defineProperty(fileInput, "files", { value: [file] });
    await fireEvent.change(fileInput);
    expect(await waitFor(() => getByText("string upload error"))).toBeTruthy();
  });

  it("paste URL with empty value does not call API", async () => {
    const item = makeSRSItemDetail({ id: 1 });
    const { getByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await fireEvent.click(getByText("Set"));
    expect(mockSetFromUrl).not.toHaveBeenCalled();
  });

  it("clicking close button calls onclose", async () => {
    const onclose = vi.fn();
    const item = makeSRSItemDetail({ id: 1 });
    const { getByLabelText } = render(ImageEditModal, {
      props: { item, onclose, onupdated: vi.fn() },
    });
    await fireEvent.click(getByLabelText("Close"));
    expect(onclose).toHaveBeenCalled();
  });

  it("file input change with no file does not call API", async () => {
    const item = makeSRSItemDetail({ id: 1 });
    const { container } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
    Object.defineProperty(fileInput, "files", { value: [] });
    await fireEvent.change(fileInput);
    expect(mockUpload).not.toHaveBeenCalled();
  });

  it("typing in search query input updates the query", async () => {
    const item = makeSRSItemDetail({ id: 1 });
    const { getByPlaceholderText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    const input = getByPlaceholderText("Search query");
    await fireEvent.input(input, { target: { value: "coffee" } });
    expect((input as HTMLInputElement).value).toBe("coffee");
  });

  // ── LanGeek (tunatale-iiwm.3) ──────────────────────────────────────────────

  const BAND = [
    {
      sense_id: 14799,
      pos: "noun",
      definition: "a narrow strip of material",
      photo_url: "https://cdn.langeek.co/photo/14799/original/?type=jpeg",
    },
    {
      sense_id: 14808,
      pos: "noun",
      definition: "a group of musicians",
      photo_url: "https://cdn.langeek.co/photo/14808/original/?type=jpeg",
    },
  ];

  it("offers each LanGeek sense with its definition, above the Pixabay photos", async () => {
    mockFetchLangeek.mockResolvedValue({ term: "band", status: "ok", senses: BAND });
    const item = makeSRSItemDetail({ id: 7, text: "banda" });

    const { findByText, getByText, container } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });

    expect(await findByText("a group of musicians")).toBeTruthy();
    expect(getByText("a narrow strip of material")).toBeTruthy();
    expect(mockFetchLangeek).toHaveBeenCalledWith(7, undefined);
    const headings = [...container.querySelectorAll("h3")].map((h) => h.textContent);
    expect(headings.indexOf("LanGeek illustrations")).toBeLessThan(
      headings.indexOf("Pixabay photos"),
    );
  });

  it("picking a LanGeek sense sets its picture", async () => {
    const onupdated = vi.fn();
    mockFetchLangeek.mockResolvedValue({ term: "band", status: "ok", senses: BAND });
    mockSetFromUrl.mockResolvedValue(imageResp(7));
    const item = makeSRSItemDetail({ id: 7, text: "banda" });

    const { findByTitle } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated },
    });
    await fireEvent.click(await findByTitle("a group of musicians"));

    await waitFor(() => {
      expect(mockSetFromUrl).toHaveBeenCalledWith(7, BAND[1].photo_url, false);
      expect(onupdated).toHaveBeenCalled();
    });
  });

  it("LanGeek still offers pictures when Pixabay has no key", async () => {
    mockFetchCandidates.mockRejectedValue(new Error("409 Pixabay API key not configured"));
    mockFetchLangeek.mockResolvedValue({ term: "band", status: "ok", senses: BAND });
    const item = makeSRSItemDetail({ id: 7, text: "banda" });

    const { findByText, queryByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });

    expect(await findByText("a group of musicians")).toBeTruthy();
    await waitFor(() => expect(queryByText("Pixabay photos")).toBeNull());
  });

  it.each([
    ["no_results", "No LanGeek illustration for “band”"],
    ["api_error", "LanGeek unavailable — try again shortly"],
  ])("a LanGeek %s says so", async (status, message) => {
    mockFetchLangeek.mockResolvedValue({ term: "band", status, senses: [] });
    const item = makeSRSItemDetail({ id: 7 });

    const { findByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });

    expect(await findByText(message)).toBeTruthy();
  });

  it("a failed LanGeek request says LanGeek is unavailable", async () => {
    mockFetchLangeek.mockRejectedValue(new Error("network down"));
    const item = makeSRSItemDetail({ id: 7 });

    const { findByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });

    expect(await findByText("LanGeek unavailable — try again shortly")).toBeTruthy();
  });

  it("LanGeek switched off shows no LanGeek section", async () => {
    const item = makeSRSItemDetail({ id: 7 });
    const { queryByText, findByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });

    await findByText("Pixabay photos");
    expect(queryByText("LanGeek illustrations")).toBeNull();
  });

  it("Search looks the typed word up in LanGeek too", async () => {
    mockFetchLangeek.mockResolvedValue({ term: "band", status: "ok", senses: BAND });
    const item = makeSRSItemDetail({ id: 7 });

    const { getByPlaceholderText, getByText, findByText } = render(ImageEditModal, {
      props: { item, onclose: vi.fn(), onupdated: vi.fn() },
    });
    await findByText("a group of musicians");
    await fireEvent.input(getByPlaceholderText("Search query"), { target: { value: "orchestra" } });
    await fireEvent.click(getByText("Search"));

    await waitFor(() => expect(mockFetchLangeek).toHaveBeenLastCalledWith(7, "orchestra"));
  });

  // tunatale-z3ze: the box searches both sources, so it sits above both.
  it("puts one search box above the LanGeek and the Pixabay pictures", async () => {
    mockFetchLangeek.mockResolvedValue({ term: "band", status: "ok", senses: BAND });
    const { findByText, getByText, getByPlaceholderText } = render(ImageEditModal, {
      props: { item: makeSRSItemDetail({ id: 7 }), onclose: vi.fn(), onupdated: vi.fn() },
    });
    const langeek = await findByText("LanGeek illustrations");

    const inOrder = [
      getByText("Search for a picture"),
      getByPlaceholderText("Search query"),
      langeek,
      getByText("Pixabay photos"),
    ];
    for (const [i, el] of inOrder.slice(1).entries()) {
      expect(
        inOrder[i].compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    }
  });

  it("without a Pixabay key the box still searches LanGeek", async () => {
    mockFetchCandidates.mockRejectedValue(new Error("409 Pixabay API key not configured"));
    mockFetchLangeek.mockResolvedValue({ term: "band", status: "ok", senses: BAND });
    const { getByPlaceholderText, getByText, queryByText, findByText } = render(ImageEditModal, {
      props: { item: makeSRSItemDetail({ id: 7 }), onclose: vi.fn(), onupdated: vi.fn() },
    });
    await findByText("a group of musicians");
    await waitFor(() => expect(queryByText("Pixabay photos")).toBeNull());

    await fireEvent.input(getByPlaceholderText("Search query"), { target: { value: "orchestra" } });
    await fireEvent.click(getByText("Search"));

    await waitFor(() => expect(mockFetchLangeek).toHaveBeenLastCalledWith(7, "orchestra"));
  });

  it("with neither source to search there is no box", async () => {
    mockFetchCandidates.mockRejectedValue(new Error("409 Pixabay API key not configured"));
    const { queryByPlaceholderText, queryByText } = render(ImageEditModal, {
      props: { item: makeSRSItemDetail({ id: 7 }), onclose: vi.fn(), onupdated: vi.fn() },
    });

    await waitFor(() => expect(queryByPlaceholderText("Search query")).toBeNull());
    expect(queryByText("Search for a picture")).toBeNull();
  });

  // tunatale-fau0.5: a picture another card already shows is refused until the
  // learner answers the design's question: same meaning, or a different use.
  describe("picture another card already shows", () => {
    const shared = { id: 1772, text: "samfunn" };
    const file = new File(["x"], "p.jpg", { type: "image/jpeg" });

    async function uploadShared(onupdated = vi.fn(), onclose = vi.fn()) {
      mockUpload.mockRejectedValueOnce(pictureShown(shared));
      const r = render(ImageEditModal, {
        props: { item: makeSRSItemDetail({ id: 1, text: "forhold" }), onclose, onupdated },
      });
      const fileInput = r.container.querySelector('input[type="file"]') as HTMLInputElement;
      Object.defineProperty(fileInput, "files", { value: [file] });
      await fireEvent.change(fileInput);
      return r;
    }

    it("asks the question, naming the other card, and saves nothing yet", async () => {
      const onupdated = vi.fn();
      const { findByRole, queryByRole } = await uploadShared(onupdated);
      const ask = await findByRole("group", { name: "Same meaning or different use?" });
      expect(ask.textContent).toContain("Card 1772");
      expect(ask.textContent).toContain("samfunn");
      expect(queryByRole("alert")).toBeNull(); // a question, not an error
      expect(mockUpload).toHaveBeenCalledTimes(1);
      expect(mockUpload).toHaveBeenCalledWith(1, file, false);
      expect(onupdated).not.toHaveBeenCalled();
    });

    it("same meaning re-sends the picture with the answer and says which card was suspended", async () => {
      const onupdated = vi.fn();
      const { findByRole, getByText, queryByRole } = await uploadShared(onupdated);
      await findByRole("group", { name: "Same meaning or different use?" });
      mockUpload.mockResolvedValueOnce(
        imageResp(1, "http://x/new.jpg", shared, { id: 1, text: "forhold" }),
      );
      await fireEvent.click(getByText("Same meaning: share it"));

      expect(mockUpload).toHaveBeenLastCalledWith(1, file, true);
      const note = await findByRole("status");
      expect(note.textContent).toContain("card 1772");
      expect(note.textContent).toContain("“forhold” production card suspended");
      expect(queryByRole("group", { name: "Same meaning or different use?" })).toBeNull();
      expect(onupdated).not.toHaveBeenCalled();
      await fireEvent.click(getByText("Done"));
      expect(onupdated).toHaveBeenCalledTimes(1);
    });

    it("same meaning with no card left to suspend says only that it was shared", async () => {
      const { findByRole, getByText } = await uploadShared();
      await findByRole("group", { name: "Same meaning or different use?" });
      mockUpload.mockResolvedValueOnce(imageResp(1, "http://x/new.jpg", shared, null));
      await fireEvent.click(getByText("Same meaning: share it"));
      const note = await findByRole("status");
      expect(note.textContent).toContain("samfunn");
      expect(note.textContent).not.toContain("suspended");
    });

    it("different use sends nothing more and keeps the editor open to pick another", async () => {
      const onupdated = vi.fn();
      const onclose = vi.fn();
      const { findByRole, getByText, queryByRole } = await uploadShared(onupdated, onclose);
      await findByRole("group", { name: "Same meaning or different use?" });
      await fireEvent.click(getByText("Different use: pick another"));

      expect(mockUpload).toHaveBeenCalledTimes(1);
      expect(queryByRole("group", { name: "Same meaning or different use?" })).toBeNull();
      expect((await findByRole("status")).textContent).toContain(
        "Pick a picture that tells the two words apart",
      );
      expect(onupdated).not.toHaveBeenCalled();
      expect(onclose).not.toHaveBeenCalled();
      expect(getByText("Paste URL")).toBeTruthy(); // the pickers are still there
    });

    it("closing with × after a shared save still refreshes the list", async () => {
      const onupdated = vi.fn();
      const onclose = vi.fn();
      const { findByRole, getByText, getByLabelText } = await uploadShared(onupdated, onclose);
      await findByRole("group", { name: "Same meaning or different use?" });
      mockUpload.mockResolvedValueOnce(imageResp(1, "http://x/new.jpg", shared));
      await fireEvent.click(getByText("Same meaning: share it"));
      await findByRole("status");
      await fireEvent.click(getByLabelText("Close"));
      expect(onupdated).toHaveBeenCalledTimes(1);
      expect(onclose).not.toHaveBeenCalled();
    });

    it("closing while it asks saves nothing and refreshes nothing", async () => {
      const onupdated = vi.fn();
      const onclose = vi.fn();
      const { findByRole, container } = await uploadShared(onupdated, onclose);
      await findByRole("group", { name: "Same meaning or different use?" });
      await fireEvent.keyDown(container.querySelector(".backdrop")!, { key: "Escape" });
      expect(onclose).toHaveBeenCalledTimes(1);
      expect(onupdated).not.toHaveBeenCalled();
    });

    it("another refusal is still an error", async () => {
      mockUpload.mockRejectedValueOnce(
        Object.assign(new Error("PUT x: Content is not an image"), { status: 422 }),
      );
      const { container, findByRole, queryByRole } = render(ImageEditModal, {
        props: { item: makeSRSItemDetail({ id: 1 }), onclose: vi.fn(), onupdated: vi.fn() },
      });
      const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
      Object.defineProperty(fileInput, "files", { value: [file] });
      await fireEvent.change(fileInput);
      expect((await findByRole("alert")).textContent).toContain("Content is not an image");
      expect(queryByRole("group", { name: "Same meaning or different use?" })).toBeNull();
    });

    it("a 409 that is not a shared picture is still an error", async () => {
      mockUpload.mockRejectedValueOnce(
        Object.assign(new Error("PUT x: Cloze cards have no image field"), {
          status: 409,
          detail: "Cloze cards have no image field",
        }),
      );
      const { container, findByRole, queryByRole } = render(ImageEditModal, {
        props: { item: makeSRSItemDetail({ id: 1 }), onclose: vi.fn(), onupdated: vi.fn() },
      });
      const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement;
      Object.defineProperty(fileInput, "files", { value: [file] });
      await fireEvent.change(fileInput);
      expect((await findByRole("alert")).textContent).toContain("no image field");
      expect(queryByRole("group", { name: "Same meaning or different use?" })).toBeNull();
    });

    it("same meaning that fails says why and keeps asking", async () => {
      const { findByRole, getByText } = await uploadShared();
      await findByRole("group", { name: "Same meaning or different use?" });
      mockUpload.mockRejectedValueOnce(new Error("PUT x: Image exceeds 10 MB limit"));
      await fireEvent.click(getByText("Same meaning: share it"));
      expect((await findByRole("alert")).textContent).toContain("10 MB");
      expect(await findByRole("group", { name: "Same meaning or different use?" })).toBeTruthy();
    });

    it("a failure that is not an Error is still shown", async () => {
      const { findByRole, getByText } = await uploadShared();
      await findByRole("group", { name: "Same meaning or different use?" });
      mockUpload.mockRejectedValueOnce("offline");
      await fireEvent.click(getByText("Same meaning: share it"));
      expect((await findByRole("alert")).textContent).toContain("offline");
    });

    it("a pasted URL with the same meaning re-sends that URL", async () => {
      mockSetFromUrl.mockRejectedValueOnce(pictureShown(shared));
      mockSetFromUrl.mockResolvedValueOnce(imageResp(3, "http://x/new.jpg", shared));
      const { getByPlaceholderText, getByText, findByRole } = render(ImageEditModal, {
        props: { item: makeSRSItemDetail({ id: 3 }), onclose: vi.fn(), onupdated: vi.fn() },
      });
      await fireEvent.input(getByPlaceholderText(/https:\/\/example\.com/), {
        target: { value: " http://x/n.jpg " },
      });
      await fireEvent.click(getByText("Set"));
      await findByRole("group", { name: "Same meaning or different use?" });
      await fireEvent.click(getByText("Same meaning: share it"));
      await findByRole("status");
      expect(mockSetFromUrl).toHaveBeenLastCalledWith(3, "http://x/n.jpg", true);
    });

    it("a candidate pick asks too, and same meaning re-sends its URL", async () => {
      mockFetchCandidates.mockResolvedValue({
        query: "water",
        status: "ok",
        candidates: [
          {
            preview_url: "http://x/a.jpg",
            webformat_url: "http://x/b.jpg",
            tags: "water",
            width: 1,
            height: 1,
            likes: 0,
          },
        ],
      });
      mockSetFromUrl.mockRejectedValueOnce(pictureShown(shared));
      mockSetFromUrl.mockResolvedValueOnce(imageResp(2, "http://x/new.jpg", shared));
      const { container, findByRole, getByText } = render(ImageEditModal, {
        props: { item: makeSRSItemDetail({ id: 2 }), onclose: vi.fn(), onupdated: vi.fn() },
      });
      await waitFor(() => expect(container.querySelector(".candidate-btn")).toBeTruthy());
      await fireEvent.click(container.querySelector(".candidate-btn")!);
      await findByRole("group", { name: "Same meaning or different use?" });
      await fireEvent.click(getByText("Same meaning: share it"));
      await findByRole("status");
      expect(mockSetFromUrl).toHaveBeenNthCalledWith(1, 2, "http://x/b.jpg", false);
      expect(mockSetFromUrl).toHaveBeenNthCalledWith(2, 2, "http://x/b.jpg", true);
    });

    it("a pasted URL asks too", async () => {
      mockSetFromUrl.mockRejectedValueOnce(pictureShown(shared));
      const { getByPlaceholderText, getByText, findByRole } = render(ImageEditModal, {
        props: { item: makeSRSItemDetail({ id: 3 }), onclose: vi.fn(), onupdated: vi.fn() },
      });
      await fireEvent.input(getByPlaceholderText(/https:\/\/example\.com/), {
        target: { value: "http://x/n.jpg" },
      });
      await fireEvent.click(getByText("Set"));
      expect(
        (await findByRole("group", { name: "Same meaning or different use?" })).textContent,
      ).toContain("samfunn");
    });
  });
});
