import type {HTMLAttributes, ImgHTMLAttributes} from "react"

import clsx from "clsx"

export interface AgentaMarkProps extends ImgHTMLAttributes<HTMLImageElement> {
    markClassName?: string
}

export const AgentaMark = ({className, markClassName: _unused, ...props}: AgentaMarkProps) => (
    <img
        src="/m/assets/logo-white1.png"
        alt="80degrees"
        className={clsx("size-7 shrink-0 object-contain", className)}
        {...props}
    />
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
    <div className={clsx("inline-flex items-center gap-2.5", className)} {...props}>
        <img
            src="/m/assets/logo-white1.png"
            alt="80degrees"
            className="h-6 w-6 shrink-0 object-contain"
        />
        <span className="text-[15px] font-semibold tracking-tight text-foreground select-none">
            80degrees
        </span>
    </div>
)
