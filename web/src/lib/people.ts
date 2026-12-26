/** Only an approver may decide, so the role can be said with the name. */
export const decider = (name: string | null | undefined) => (name ? `${name}, Approver` : "a person")

export const initials = (name: string) => name.split(/[\s_-]+/).filter(Boolean).slice(0, 2).map((word) => word[0]).join("")
