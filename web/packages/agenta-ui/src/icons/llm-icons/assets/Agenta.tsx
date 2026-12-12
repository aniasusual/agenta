import {IconProps} from "./types"

/**
 * 80degrees brand mark, for a connection 80degrees provisioned.
 *
 * Traced from the sidebar's mark (`SidebarLogo`) rather than imported.
 */
const Agenta = ({...props}: IconProps) => {
    return (
        <svg
            width="100%"
            height="100%"
            viewBox="0 0 512 512"
            fill="none"
            xmlns="http://www.w3.org/2000/svg"
            {...props}
        >
            <path
                d="M 378.2 319.3 A 152 152 0 1 1 327.3 131.5"
                stroke="currentColor"
                strokeWidth="54.6"
                strokeLinecap="round"
                className="text-[#B2451F]"
            />
            <circle cx="424.3" cy="169.3" r="33.5" fill="currentColor" className="text-[#B2451F]" />
        </svg>
    )
}

export default Agenta
