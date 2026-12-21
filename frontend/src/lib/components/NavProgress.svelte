<script lang="ts">
	/**
	 * The thin moving bar under the header while the next page loads
	 * (tunatale-xnv9.12, rule 1). A page whose load() waits on the server leaves
	 * the old page standing, which on a slow connection reads as a missed tap.
	 */
	import { navigating } from '$app/state';
</script>

{#if navigating.to}
	<div class="nav-progress" aria-hidden="true"><i></i></div>
{/if}

<style>
	.nav-progress {
		position: absolute;
		left: 0;
		right: 0;
		bottom: -3px;
		height: 3px;
		overflow: hidden;
		pointer-events: none;
		/* A page already in hand opens without a flash. */
		animation: nav-progress-show 0s 100ms both;
	}
	i {
		position: absolute;
		inset: 0;
		width: 40%;
		background: var(--color-brand);
		animation: nav-progress-go 1.1s ease-in-out infinite;
	}
	@keyframes nav-progress-show {
		from {
			opacity: 0;
		}
		to {
			opacity: 1;
		}
	}
	@keyframes nav-progress-go {
		from {
			left: -40%;
		}
		to {
			left: 100%;
		}
	}
	@media (prefers-reduced-motion: reduce) {
		i {
			width: 100%;
			animation: none;
		}
	}
</style>
