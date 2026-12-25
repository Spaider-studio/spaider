import { Brain, ClipboardCheck, Database, Globe2, GraduationCap, History, type LucideIcon, Settings, Share2 } from "lucide-react";
import type { OrgRight } from "@/lib/access";

export interface Page {
  href: string;
  label: string;
  /** What someone finds there, for the search. */
  about: string;
}

/** One item of the menu. Its pages are tabs under the header. */
export interface Place {
  label: string;
  icon: LucideIcon;
  pages: Page[];
  needs?: OrgRight;
}

const one = (href: string, label: string, about: string): Page => ({ href, label, about });

export const PLACES: Place[] = [
  { label: "Reviews", icon: ClipboardCheck, pages: [one("/reviews", "Reviews", "Decide what the memory may believe")] },
  { label: "Memory", icon: Brain, pages: [one("/studio", "Memory", "Ask, add, and see what is known")] },
  { label: "Knowledge bases", icon: Database, pages: [one("/agents", "Knowledge bases", "Create, export, keys")] },
  {
    label: "Activity",
    icon: History,
    pages: [
      one("/audit", "Audit log", "What was added, asked and decided, and by whom"),
      one("/learning", "Learning", "What it learned by itself"),
      one("/usage", "Usage", "How often it is used"),
    ],
  },
  { label: "Settings", icon: Settings, pages: [one("/settings", "Settings", "Your key, services, erase data")] },
];

export const ADVANCED: Place[] = [
  {
    label: "People and sharing",
    icon: Share2,
    pages: [
      one("/members", "Members", "Who may read, write and decide"),
      one("/sharing", "Sharing", "Knowledge from one knowledge base in another"),
    ],
  },
  {
    label: "Training",
    icon: GraduationCap,
    pages: [
      one("/synthesizer", "Training data", "Examples made from what is known"),
      one("/train", "Training", "A model of your own, if it is measurably better"),
    ],
  },
  {
    label: "All knowledge bases",
    icon: Globe2,
    pages: [one("/multiverse", "All knowledge bases", "Everything in one picture")],
    needs: "org.admin",
  },
];

const under = (href: string, pathname: string) => pathname === href || pathname.startsWith(`${href}/`);

export const isIn = (place: Place, pathname: string) => place.pages.some((page) => under(page.href, pathname));

export function whereIs(pathname: string): { place?: Place; page?: Page } {
  const place = [...PLACES, ...ADVANCED].find((candidate) => isIn(candidate, pathname));
  return { place, page: place?.pages.find((page) => under(page.href, pathname)) };
}
