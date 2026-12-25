"use client";

import { NODE_TYPE_COLORS } from "@/lib/constants";
import { wash } from "@/lib/paint";
import { cn } from "@/lib/utils";

interface Props {
  type: string;
  className?: string;
  small?: boolean;
}

export default function Badge({ type, className, small }: Props) {
  const color = NODE_TYPE_COLORS[type] ?? NODE_TYPE_COLORS.OTHER;

  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full font-medium",
        small ? "px-1.5 py-0.5 text-xs" : "px-2.5 py-0.5 text-xs",
        className
      )}
      style={{
        backgroundColor: wash(color, 13),
        color,
        border: `1px solid ${wash(color, 27)}`,
      }}
    >
      {type}
    </span>
  );
}
