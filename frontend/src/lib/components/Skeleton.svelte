<script lang="ts">
	/**
	 * The place something on its way will take (tunatale-xnv9.12, rule 2): a
	 * shimmer the size of the real thing, so nothing moves when it lands.
	 *
	 * It holds its space at once and shows only after a short delay, so a quick
	 * load does not flicker. It carries no text: a "0" in here would be a zero
	 * on the page (rule 3). As an inline box it is one line of the text it stands
	 * in for, so the parent's own type sets the height.
	 */
	interface Props {
		/** Any CSS width: `8ch` for a word, `100%` for a line. */
		width?: string;
		/** Only for something that is not a line of text. */
		height?: string;
		round?: boolean;
		/** Nothing is on its way any more: the load failed. Holds the place without the shimmer. */
		still?: boolean;
	}
	let { width = '8ch', height, round = false, still = false }: Props = $props();
</script>

<span class="sk" class:round class:still style:width style:height aria-hidden="true">&nbsp;</span>

<style>
	.sk {
		display: inline-block;
		box-sizing: border-box;
		max-width: 100%;
		border-radius: 6px;
		color: transparent;
		user-select: none;
		background: linear-gradient(100deg, var(--skeleton) 35%, var(--skeleton-glint) 50%, var(--skeleton) 65%)
			0 / 300% 100%;
		animation:
			sk-show 0s 150ms both,
			sk-shimmer 1.5s linear infinite;
	}
	.round {
		border-radius: 50%;
	}
	.still {
		background: var(--skeleton);
		opacity: 0.6;
		animation: none;
	}
	@keyframes sk-show {
		from {
			opacity: 0;
		}
		to {
			opacity: 1;
		}
	}
	@keyframes sk-shimmer {
		from {
			background-position: 100% 0;
		}
		to {
			background-position: -50% 0;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.sk:not(.still) {
			animation: sk-show 0s 150ms both;
		}
	}
</style>
