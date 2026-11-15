import type {HTMLAttributes, ImgHTMLAttributes} from "react"

import clsx from "clsx"

export interface AgentaMarkProps extends ImgHTMLAttributes<HTMLImageElement> {
    markClassName?: string
}

export const AgentaMark = ({className, markClassName: _unused, ...props}: AgentaMarkProps) => (
    <>
        <img
            src="/m/assets/80dark.png"
            alt="80degrees"
            className={clsx("hidden h-6 w-auto shrink-0 object-contain dark:block", className)}
            {...props}
        />
        <img
            src="/m/assets/80light.png"
            alt="80degrees"
            className={clsx("block h-6 w-auto shrink-0 object-contain dark:hidden", className)}
            {...props}
        />
    </>
)

export interface AgentaWordmarkProps extends HTMLAttributes<HTMLDivElement> {
    markClassName?: string
    width?: number | string
    height?: number | string
}

export const AgentaWordmark = ({
    className,
    markClassName: _unused,
    width: _w,
    height: _h,
    ...props
}: AgentaWordmarkProps) => (
    <div className={clsx("inline-flex items-center", className)} {...props}>
        <img
            src="/m/assets/80dark.png"
            alt="80degrees"
            className="hidden h-6 w-auto shrink-0 object-contain dark:block"
        />
        <img
            src="/m/assets/80light.png"
            alt="80degrees"
            className="block h-6 w-auto shrink-0 object-contain dark:hidden"
        />
    </div>
)
