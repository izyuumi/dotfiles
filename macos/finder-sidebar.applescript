-- Finder Settings > Sidebar; English macOS UI and Accessibility are required.
-- Custom favorites and the mixed Hard disks checkbox are intentionally untouched.
on run argv
    set checkOnly to ((argv contains "--check") or (argv contains "--check-open"))
    set wanted to {{"Recents", 0}, {"Shared", 0}, {"Applications", 1}, {"Desktop", 0}, {"Documents", 0}, {"Downloads", 1}, {"Movies", 0}, {"Music", 0}, {"Pictures", 0}, {"External disks", 1}, {"CDs, DVDs, and iOS Devices", 1}, {"AirDrop", 1}, {"Bonjour computers", 1}, {"Connected servers", 1}, {"Trash", 1}, {"Recent Tags", 0}}
    if argv does not contain "--check" then
        tell application "Finder" to activate
        tell application "System Events"
            keystroke "," using command down
            repeat 40 times
                if exists window "Finder Settings" of process "Finder" then exit repeat
                delay 0.25
            end repeat
            tell process "Finder" to click button "Sidebar" of toolbar 1 of window "Finder Settings"
        end tell
    end if
    tell application "System Events" to tell process "Finder"
        repeat 40 times
            if exists scroll area 1 of window "Finder Settings" then exit repeat
            delay 0.25
        end repeat
        tell scroll area 1 of window "Finder Settings"
            repeat with pair in wanted
                set labelText to item 1 of pair
                if not (exists (first checkbox whose description is labelText)) then error "Missing sidebar control: " & labelText
            end repeat
            repeat with pair in wanted
                set labelText to item 1 of pair
                set desired to item 2 of pair
                set boxRef to first checkbox whose description is labelText
                set actual to value of boxRef
                if actual is not desired then
                    if checkOnly then error "Sidebar mismatch: " & labelText
                    if actual is not 0 and actual is not 1 then error "Mixed sidebar control: " & labelText
                    click boxRef
                    delay 0.2
                    if value of boxRef is not desired then error "Could not set sidebar control: " & labelText
                end if
            end repeat
        end tell
    end tell
    return "Finder sidebar checkboxes match."
end run
