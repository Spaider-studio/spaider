import { formatCount } from "@/lib/utils";

/**
 * Says that only a part of a large graph is loaded, and where to see more. Lies
 * over the graph without blocking it.
 */
export default function PartNotice({
  loaded,
  total,
  overview,
  filtering,
}: {
  loaded: number;
  total: number;
  /** All knowledge bases together, which have no cluster view. */
  overview: boolean;
  filtering: boolean;
}) {
  return (
    <p className="absolute bottom-16 left-1/2 -translate-x-1/2 z-40 max-w-[90%] bg-amber-500/10 border border-amber-500/50 text-amber-400 px-4 py-2 rounded-md backdrop-blur-md text-xs pointer-events-none select-none">
      {formatCount(loaded)} of {formatCount(total)} things are loaded.{" "}
      {filtering && "Search and filters cover only those. "}
      {overview ? "Choose a knowledge base to see more of it." : "The cluster view covers all of them."}
    </p>
  );
}
