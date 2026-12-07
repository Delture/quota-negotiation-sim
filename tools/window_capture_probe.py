"""Read-only capture of a specific owned test window, never the desktop."""
import ctypes
from ctypes import wintypes
from pathlib import Path

def capture_window(pid,path):
    from PIL import Image
    user=ctypes.WinDLL('user32',use_last_error=True)
    gdi=ctypes.WinDLL('gdi32',use_last_error=True)
    cb=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes=[wintypes.HWND]
    user.GetWindowRect.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
    user.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    found=[]
    @cb
    def visit(hwnd,_):
        value=wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd,ctypes.byref(value))
        if value.value==pid and user.IsWindowVisible(hwnd):found.append(hwnd)
        return True
    user.EnumWindows.argtypes=[cb,wintypes.LPARAM]
    user.EnumWindows(visit,0)
    if not found:raise RuntimeError('No visible window for own PID')
    hwnd=found[0];rect=wintypes.RECT()
    # A non-DPI-aware probe receives logical bounds, which clips a 150% WebView.
    # Change only this thread's query context and immediately restore it.
    user.SetThreadDpiAwarenessContext.argtypes=[ctypes.c_void_p]
    user.SetThreadDpiAwarenessContext.restype=ctypes.c_void_p
    previous=user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:user.GetWindowRect(hwnd,ctypes.byref(rect))
    finally:
        if previous:user.SetThreadDpiAwarenessContext(previous)
    width,height=rect.right-rect.left,rect.bottom-rect.top
    title=ctypes.create_unicode_buffer(2048);user.GetWindowTextW(hwnd,title,2048)
    user.GetDC.argtypes=[wintypes.HWND];user.GetDC.restype=wintypes.HDC
    user.ReleaseDC.argtypes=[wintypes.HWND,wintypes.HDC]
    gdi.CreateCompatibleDC.argtypes=[wintypes.HDC];gdi.CreateCompatibleDC.restype=wintypes.HDC
    gdi.CreateCompatibleBitmap.argtypes=[wintypes.HDC,ctypes.c_int,ctypes.c_int];gdi.CreateCompatibleBitmap.restype=wintypes.HBITMAP
    gdi.SelectObject.argtypes=[wintypes.HDC,wintypes.HGDIOBJ];gdi.SelectObject.restype=wintypes.HGDIOBJ
    gdi.DeleteObject.argtypes=[wintypes.HGDIOBJ];gdi.DeleteDC.argtypes=[wintypes.HDC]
    user.PrintWindow.argtypes=[wintypes.HWND,wintypes.HDC,wintypes.UINT]
    dc=user.GetDC(hwnd);memory=gdi.CreateCompatibleDC(dc);bitmap=gdi.CreateCompatibleBitmap(dc,width,height)
    old=gdi.SelectObject(memory,bitmap)
    class Info(ctypes.Structure):
        _fields_=[('size',wintypes.DWORD),('width',wintypes.LONG),('height',wintypes.LONG),('planes',wintypes.WORD),('bits',wintypes.WORD),('compression',wintypes.DWORD),('image_size',wintypes.DWORD),('x',wintypes.LONG),('y',wintypes.LONG),('used',wintypes.DWORD),('important',wintypes.DWORD)]
    try:
        ok=user.PrintWindow(hwnd,memory,2)
        info=Info(ctypes.sizeof(Info),width,-height,1,32,0,0,0,0,0,0)
        pixels=ctypes.create_string_buffer(width*height*4)
        gdi.GetDIBits.argtypes=[wintypes.HDC,wintypes.HBITMAP,wintypes.UINT,wintypes.UINT,ctypes.c_void_p,ctypes.c_void_p,wintypes.UINT]
        rows=gdi.GetDIBits(memory,bitmap,0,height,pixels,ctypes.byref(info),0)
        if rows!=height:raise RuntimeError('Window capture failed')
        Image.frombuffer('RGB',(width,height),pixels,'raw','BGRX',0,1).save(path)
        return {'window':int(hwnd),'title':title.value,'width':width,'height':height,'print_window_result':ok,'path':str(path)}
    finally:
        gdi.SelectObject(memory,old);gdi.DeleteObject(bitmap);gdi.DeleteDC(memory);user.ReleaseDC(hwnd,dc)
