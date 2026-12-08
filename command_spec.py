SUPPORTED_COMMANDS = {
    "OPEN_APPLICATION",
    "OPEN_WEBSITE",
    "SEARCH",
    "YOUTUBE_SEARCH",
    "CLOSE_APPLICATION",
    "CREATE_FOLDER",
    "CREATE_FILE",
    "DELETE_FILE",
    "DELETE_FOLDER",
    "LIST_FILES",
    "CURRENT_DIRECTORY",
    "SYSTEM_INFO",
    "SPEAKER_VOLUME",
    "MUTE_SPEAKERS",
    "BRIGHTNESS",
    "LOCK_SCREEN",
    "WRITE_CODE",
    "BUILD_WEBSITE",
}

SUPPORTED_APPLICATIONS = {
    "firefox",
    "google-chrome",
    "chromium",
}

# Known websites / aliases.
# This is NOT a whitelist.
# The AI can generate URLs for other websites too.
SUPPORTED_WEBSITES = {
    "youtube.com",
    "www.youtube.com",
    "facebook.com",
    "www.facebook.com",
    "google.com",
    "www.google.com",
}

SUPPORTED_SEARCH_ENGINES = {
    "google",
    "youtube",
}
