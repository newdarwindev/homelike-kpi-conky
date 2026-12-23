-- Exercise the desktop layout and Cairo renderer with fixed inputs in a
-- display-free Conky process. The normal layout fallback is 1920x1080 at 96 DPI.
local dir = assert(os.getenv('CONKY_DIR'))
local now = assert(tonumber(os.getenv('DASHBOARD_TIME')))
os.time = function() return now end
dofile(dir .. '/kpi.lua')
local env = setmetatable({conky={}}, {__index=_G})
local layout = assert(loadfile(dir .. '/layout.lua', 't', env))

local values = {
    ['loadavg 1']='2.1', ['loadavg 2']='2.4', ['loadavg 3']='2.0',
    mem='12 GiB', memmax='32 GiB', memavail='20 GiB',
    diskio_read='1.2 MiB', diskio_write='380 KiB',
    nodename='demo-desktop', kernel='Linux 6.12', uptime_short='4d 10h',
}
for zone, offset in pairs({['America/New_York']=-5, ['Asia/Tbilisi']=4}) do
    local key = 'tztime ' .. zone .. ' '
    values[key .. '%Z'] = offset == -5 and 'EST' or '+04'
    for _, format in ipairs({'%H:%M', '%S', '%A, %d %B %Y'}) do
        values[key .. format] = os.date('!' .. format, now + offset * 3600)
    end
end

function conky_parse(expression)
    local name = expression:sub(3,-2)
    return assert(values[name], 'Missing fixture metric ' .. name)
end

function conky_preview()
    local image = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, 1920, 1080)
    for _, name in ipairs({'repos', 'clock', 'kpi'}) do
        layout(name)
        local cfg = env.conky.config
        local w,h = cfg.minimum_width, cfg.minimum_height
        local x = cfg.alignment == 'top_right' and 1920-w-cfg.gap_x or cfg.gap_x
        local y = cfg.alignment == 'bottom_left' and 1080-h-cfg.gap_y or cfg.gap_y
        local surface = cairo_surface_create_for_rectangle(image, x, y, w, h)
        conky_window = {width=w, height=h}
        conky_surface = function() return surface end
        -- Fill the two scrolling histories without waiting for real samples.
        for tick = 1, name == 'clock' and 230 or 1 do
            values['cpu cpu0'] = tostring(12 + tick*7%13 + (tick%53 < 8 and 25 or 0))
            values.memperc = tostring(36 + math.floor(tick/40)%3)
            conky_dashboard(name)
        end
        cairo_surface_destroy(surface)
    end
    cairo_surface_write_to_png(image, os.getenv('XDG_RUNTIME_DIR') .. '/dashboard.png')
    cairo_surface_destroy(image)
    return ''
end
