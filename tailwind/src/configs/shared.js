module.exports = ({ primary, primaryDark }) => ({
    content: [
        "../templates/**/*.html",
        "../**/templates/**/*.html",
        "../ts_src/**/*.{js,jsx,ts,tsx}",
        "!../node_modules/**",
        "!../.venv/**",
        "!../venv/**",
    ],
    theme: {
        extend: {
            colors: {
                primary: primary,
                "primary-dark": primaryDark,
                neutral_back: {
                    DEFAULT: "#E5E7EB",
                    mid: "#343A40",
                    dark: "#1C211E",
                },
            },
            typography: {
                DEFAULT: {
                    css: {
                        lineHeight: "1.4",
                    },
                },
            },
            maxHeight: {
                "70-screen": "70vh",
            },
            outline: {
                "primary-500": primary["500"],
            },
        },
    },
    plugins: [
        require("@tailwindcss/forms"),
        require("@tailwindcss/typography"),
    ],
    corePlugins: {
        preflight: false,
        visibility: false, // Temporary fix for navbar
        textOpacity: false, // Disable text opacity for safari compatability
    },
    important: true,
});