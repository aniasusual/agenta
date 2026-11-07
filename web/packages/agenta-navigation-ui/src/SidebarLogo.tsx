import type {ReactNode} from "react"

/**
 * The brand header pinned at the top of the rail: logo mark + name expanded, mark alone collapsed.
 *
 * Uses logo-white1.png at 28x28px (size-7), matching the geometry of the toggle button.
 */
export const SidebarLogo = ({collapsed, toggle}: {collapsed: boolean; toggle?: ReactNode}) => (
    <div
        className={[
            // mt/ml push the whole centred row away from the corner; padding alone read as
            // no change because the 48px row's centring already held the logo 14px down.
            "flex h-8 shrink-0 items-center mt-1.5 mb-1",
            // pr-3, not pr-2: the toggle is an icon in a borderless box, so at 8px its glyph sat
            // closer to the rail's edge than the nav rows' labels sit to theirs.
            collapsed ? "justify-center" : toggle ? "justify-between ml-2 px-3" : "px-3",
        ].join(" ")}
    >
        {collapsed ? (
            (toggle ?? (
                <img
                    src="/m/assets/logo-white1.png"
                    alt="80degrees"
                    className="size-7 shrink-0 object-contain"
                />
            ))
        ) : (
            <>
                <div className="flex items-center gap-2.5 min-w-0">
                    <img
                        src="/m/assets/logo-white1.png"
                        alt="80degrees"
                        className="size-7 shrink-0 object-contain"
                    />
                    <span className="text-[15px] font-semibold tracking-tight text-foreground select-none truncate">
                        80degrees
                    </span>
                </div>
                {toggle}
            </>
        )}
    </div>
)
