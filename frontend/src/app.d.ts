// See https://svelte.dev/docs/kit/types#app.d.ts
// for information about these interfaces
declare global {
  namespace App {
    // interface Error {}
    // interface Locals {}
    // interface PageData {}
    interface PageState {
      /** The verb chart is open over the page, at this place (VerbChartOverlay.svelte). */
      chart?: import("#lib/verbChartLink.js").ChartPlace;
    }
    // interface Platform {}
  }
}

export {};
