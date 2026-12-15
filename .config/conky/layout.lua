-- The same margins and gutters are used by all three independent windows.
local name = ...
local dir = os.getenv('CONKY_DIR') or (os.getenv('HOME') .. '/.config/conky')
local remote = os.getenv('XRDP_SESSION')
-- Conky applies X screen DPI scaling to both window sizes and gaps.
-- Compute the layout in device pixels, then convert every dimension once.
local screen = io.popen('xdpyinfo 2>/dev/null')
local info = screen:read('*a')
screen:close()
local w_pixels, h_pixels = info:match('dimensions:%s+(%d+)x(%d+)')
local width, height = tonumber(w_pixels) or 1920, tonumber(h_pixels) or 1080
local dpi = tonumber(info:match('resolution:%s+(%d+)x')) or 96
local function round(n) return math.floor(n + 0.5) end
local function points(n) return round(n * 96 / dpi) end
local scale = math.min(width / 1920, height / 1080)
local margin = math.max(5, round(12 * scale))
local side = round(508 * scale)
local strip = round(270 * scale)
local top = height - 3 * margin - strip
if remote then
    margin = 10
    top = math.min(height - margin * 2, 880)
    side = math.min(width - margin * 2, round(top * 508 / 774))
end
local windows = {
    clock = {'Conky World Clock', 'ConkyClock', 'top_right', side, top, 1},
    repos = {'Conky Runspindle Repositories', 'ConkyRepos', 'top_left', width - side - 3 * margin, top, 5},
    kpi = {'Conky Engineering KPIs', 'ConkyKPI', 'bottom_left', width - 2 * margin, strip, 4},
}
local w = windows[name]
conky.config = {
    alignment = w[3], gap_x = points(margin), gap_y = points(margin),
    minimum_width = points(w[4]), maximum_width = points(w[4]), minimum_height = points(w[5]),
    border_inner_margin = 0, border_outer_margin = 0, border_width = 0,
    own_window = true, own_window_type = 'desktop',
    own_window_title = w[1], own_window_class = w[2],
    own_window_hints = 'undecorated,sticky,below,skip_taskbar,skip_pager',
    own_window_colour = '#00000000',
    double_buffer = os.getenv('CONKY_X11_BACK_BUFFER') == '1', update_interval = w[6],
    use_xft = true, override_utf8_locale = true, cpu_avg_samples = 2,
    draw_shades = false, draw_outline = false, draw_borders = false,
    lua_load = dir .. '/kpi.lua', lua_draw_hook_post = 'dashboard ' .. name,
}
conky.text = [[${voffset 2}]]
