#!/usr/bin/env python3
"""
Instagram Media Backup Tool - GUI Version with Media Viewer
A graphical interface for backing up and viewing Instagram media.
"""

import json
import os
import sys
import threading
import queue
import subprocess
import webbrowser
from pathlib import Path
from datetime import datetime
from typing import Optional, List, Dict, Tuple
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

# Try to import customtkinter for modern UI
try:
    import customtkinter as ctk
    CTK_AVAILABLE = True
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
except ImportError:
    CTK_AVAILABLE = False

# Try to import PIL for image handling
try:
    from PIL import Image, ImageTk, ImageOps
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

# Import the backup module
from instagram_backup import InstagramBackup, InstagramAPI, logger

import logging


class QueueHandler(logging.Handler):
    """Logging handler that puts messages into a queue for GUI consumption."""

    def __init__(self, log_queue: queue.Queue):
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record):
        self.log_queue.put(self.format(record))


class ThumbnailCache:
    """Cache for thumbnail images to improve performance."""

    def __init__(self, max_size: int = 500):
        self.cache: Dict[str, ImageTk.PhotoImage] = {}
        self.max_size = max_size
        self.access_order: List[str] = []

    def get(self, path: str) -> Optional[ImageTk.PhotoImage]:
        if path in self.cache:
            # Move to end (most recently used)
            self.access_order.remove(path)
            self.access_order.append(path)
            return self.cache[path]
        return None

    def put(self, path: str, image: ImageTk.PhotoImage):
        if len(self.cache) >= self.max_size:
            # Remove least recently used
            oldest = self.access_order.pop(0)
            del self.cache[oldest]

        self.cache[path] = image
        self.access_order.append(path)

    def clear(self):
        self.cache.clear()
        self.access_order.clear()


class MediaViewer:
    """Media viewer component for browsing downloaded content."""

    THUMBNAIL_SIZE = (150, 150)
    PREVIEW_SIZE = (800, 600)
    SUPPORTED_IMAGES = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp'}
    SUPPORTED_VIDEOS = {'.mp4', '.mov', '.avi', '.mkv', '.webm'}

    def __init__(self, parent, output_dir_getter):
        self.parent = parent
        self.get_output_dir = output_dir_getter
        self.thumbnail_cache = ThumbnailCache()
        self.media_files: List[Path] = []
        self.filtered_files: List[Path] = []
        self.current_index = 0
        self.loading = False
        self.preview_window = None

        # Image references to prevent garbage collection
        self.photo_refs = []

        self.setup_ui()

    def setup_ui(self):
        """Setup the viewer UI."""
        if CTK_AVAILABLE:
            # Main container
            self.main_frame = ctk.CTkFrame(self.parent, fg_color="transparent")
            self.main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

            # Top controls
            controls_frame = ctk.CTkFrame(self.main_frame)
            controls_frame.pack(fill=tk.X, pady=(0, 10))

            # Left side - filters
            filter_frame = ctk.CTkFrame(controls_frame, fg_color="transparent")
            filter_frame.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=10, pady=10)

            ctk.CTkLabel(filter_frame, text="User:").pack(side=tk.LEFT)
            self.user_filter = ctk.CTkComboBox(filter_frame, values=["All Users"], width=150,
                                                command=self.apply_filters)
            self.user_filter.pack(side=tk.LEFT, padx=(5, 15))
            self.user_filter.set("All Users")

            ctk.CTkLabel(filter_frame, text="Type:").pack(side=tk.LEFT)
            self.type_filter = ctk.CTkComboBox(filter_frame,
                                                values=["All", "Images", "Videos", "Posts", "Reels", "Stories", "Highlights"],
                                                width=120, command=self.apply_filters)
            self.type_filter.pack(side=tk.LEFT, padx=(5, 15))
            self.type_filter.set("All")

            # Right side - actions
            action_frame = ctk.CTkFrame(controls_frame, fg_color="transparent")
            action_frame.pack(side=tk.RIGHT, padx=10, pady=10)

            self.refresh_btn = ctk.CTkButton(action_frame, text="Refresh", width=80,
                                              command=self.refresh_media)
            self.refresh_btn.pack(side=tk.LEFT, padx=(0, 5))

            self.slideshow_btn = ctk.CTkButton(action_frame, text="Slideshow", width=80,
                                                command=self.start_slideshow)
            self.slideshow_btn.pack(side=tk.LEFT, padx=(0, 5))

            self.open_folder_btn = ctk.CTkButton(action_frame, text="Open Folder", width=90,
                                                  command=self.open_current_folder)
            self.open_folder_btn.pack(side=tk.LEFT)

            # Stats label
            self.stats_label = ctk.CTkLabel(self.main_frame, text="No media loaded",
                                            font=ctk.CTkFont(size=12))
            self.stats_label.pack(anchor=tk.W, pady=(0, 5))

            # Thumbnail grid with scrollbar
            self.grid_container = ctk.CTkFrame(self.main_frame)
            self.grid_container.pack(fill=tk.BOTH, expand=True)

            # Create canvas and scrollbar for grid
            self.canvas = tk.Canvas(self.grid_container, bg='#2b2b2b', highlightthickness=0)
            self.scrollbar = ctk.CTkScrollbar(self.grid_container, command=self.canvas.yview)
            self.scrollable_frame = ctk.CTkFrame(self.canvas, fg_color="transparent")

            self.scrollable_frame.bind("<Configure>",
                                       lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))

            self.canvas_window = self.canvas.create_window((0, 0), window=self.scrollable_frame, anchor="nw")
            self.canvas.configure(yscrollcommand=self.scrollbar.set)

            self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

            # Bind mouse wheel
            self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
            self.canvas.bind("<Configure>", self._on_canvas_configure)

            # Navigation controls at bottom
            nav_frame = ctk.CTkFrame(self.main_frame, fg_color="transparent")
            nav_frame.pack(fill=tk.X, pady=(10, 0))

            self.page_label = ctk.CTkLabel(nav_frame, text="Page 1 of 1")
            self.page_label.pack(side=tk.LEFT)

            nav_buttons = ctk.CTkFrame(nav_frame, fg_color="transparent")
            nav_buttons.pack(side=tk.RIGHT)

            self.prev_btn = ctk.CTkButton(nav_buttons, text="← Previous", width=90,
                                          command=self.prev_page, state=tk.DISABLED)
            self.prev_btn.pack(side=tk.LEFT, padx=(0, 5))

            self.next_btn = ctk.CTkButton(nav_buttons, text="Next →", width=90,
                                          command=self.next_page, state=tk.DISABLED)
            self.next_btn.pack(side=tk.LEFT)

        else:
            # Fallback tkinter UI
            self.main_frame = ttk.Frame(self.parent)
            self.main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

            # Controls
            controls_frame = ttk.LabelFrame(self.main_frame, text="Filters", padding=10)
            controls_frame.pack(fill=tk.X, pady=(0, 10))

            ttk.Label(controls_frame, text="User:").pack(side=tk.LEFT)
            self.user_filter = ttk.Combobox(controls_frame, values=["All Users"], width=20)
            self.user_filter.pack(side=tk.LEFT, padx=(5, 15))
            self.user_filter.set("All Users")
            self.user_filter.bind("<<ComboboxSelected>>", lambda e: self.apply_filters())

            ttk.Label(controls_frame, text="Type:").pack(side=tk.LEFT)
            self.type_filter = ttk.Combobox(controls_frame,
                                            values=["All", "Images", "Videos", "Posts", "Reels", "Stories", "Highlights"],
                                            width=15)
            self.type_filter.pack(side=tk.LEFT, padx=(5, 15))
            self.type_filter.set("All")
            self.type_filter.bind("<<ComboboxSelected>>", lambda e: self.apply_filters())

            ttk.Button(controls_frame, text="Refresh", command=self.refresh_media).pack(side=tk.RIGHT, padx=(5, 0))
            ttk.Button(controls_frame, text="Slideshow", command=self.start_slideshow).pack(side=tk.RIGHT, padx=(5, 0))

            self.stats_label = ttk.Label(self.main_frame, text="No media loaded")
            self.stats_label.pack(anchor=tk.W, pady=(0, 5))

            # Canvas for thumbnails
            canvas_frame = ttk.Frame(self.main_frame)
            canvas_frame.pack(fill=tk.BOTH, expand=True)

            self.canvas = tk.Canvas(canvas_frame, bg='#333333')
            self.scrollbar = ttk.Scrollbar(canvas_frame, orient=tk.VERTICAL, command=self.canvas.yview)
            self.scrollable_frame = ttk.Frame(self.canvas)

            self.scrollable_frame.bind("<Configure>",
                                       lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))

            self.canvas_window = self.canvas.create_window((0, 0), window=self.scrollable_frame, anchor="nw")
            self.canvas.configure(yscrollcommand=self.scrollbar.set)

            self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

            self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
            self.canvas.bind("<Configure>", self._on_canvas_configure)

            # Navigation
            nav_frame = ttk.Frame(self.main_frame)
            nav_frame.pack(fill=tk.X, pady=(10, 0))

            self.page_label = ttk.Label(nav_frame, text="Page 1 of 1")
            self.page_label.pack(side=tk.LEFT)

            self.next_btn = ttk.Button(nav_frame, text="Next →", command=self.next_page, state=tk.DISABLED)
            self.next_btn.pack(side=tk.RIGHT)

            self.prev_btn = ttk.Button(nav_frame, text="← Previous", command=self.prev_page, state=tk.DISABLED)
            self.prev_btn.pack(side=tk.RIGHT, padx=(0, 5))

        # Pagination state
        self.items_per_page = 50
        self.current_page = 0

    def _on_mousewheel(self, event):
        """Handle mouse wheel scrolling."""
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_canvas_configure(self, event):
        """Handle canvas resize."""
        self.canvas.itemconfig(self.canvas_window, width=event.width)

    def refresh_media(self, event=None):
        """Scan output directory and refresh media list."""
        output_dir = self.get_output_dir()
        if not output_dir or not Path(output_dir).exists():
            self.update_stats("No output directory set")
            return

        self.loading = True
        self.media_files = []
        users = set()

        # Scan for media files
        output_path = Path(output_dir)
        for user_dir in output_path.iterdir():
            if user_dir.is_dir() and not user_dir.name.startswith('.'):
                users.add(user_dir.name)
                for media_file in user_dir.rglob('*'):
                    if media_file.is_file():
                        ext = media_file.suffix.lower()
                        if ext in self.SUPPORTED_IMAGES or ext in self.SUPPORTED_VIDEOS:
                            self.media_files.append(media_file)

        # Sort by modification time (newest first)
        self.media_files.sort(key=lambda x: x.stat().st_mtime, reverse=True)

        # Update user filter
        user_list = ["All Users"] + sorted(users)
        if CTK_AVAILABLE:
            self.user_filter.configure(values=user_list)
        else:
            self.user_filter['values'] = user_list

        self.apply_filters()
        self.loading = False

    def apply_filters(self, event=None):
        """Apply current filters to media list."""
        user = self.user_filter.get() if CTK_AVAILABLE else self.user_filter.get()
        media_type = self.type_filter.get() if CTK_AVAILABLE else self.type_filter.get()

        self.filtered_files = []

        for f in self.media_files:
            # User filter
            if user != "All Users":
                if user not in str(f):
                    continue

            # Type filter
            ext = f.suffix.lower()
            if media_type == "Images" and ext not in self.SUPPORTED_IMAGES:
                continue
            elif media_type == "Videos" and ext not in self.SUPPORTED_VIDEOS:
                continue
            elif media_type == "Posts" and "/posts/" not in str(f):
                continue
            elif media_type == "Reels" and "/reels/" not in str(f):
                continue
            elif media_type == "Stories" and "/stories/" not in str(f):
                continue
            elif media_type == "Highlights" and "/highlights/" not in str(f):
                continue

            self.filtered_files.append(f)

        self.current_page = 0
        self.display_thumbnails()
        self.update_stats(f"Showing {len(self.filtered_files)} of {len(self.media_files)} items")

    def display_thumbnails(self):
        """Display thumbnails for current page."""
        # Clear existing thumbnails
        for widget in self.scrollable_frame.winfo_children():
            widget.destroy()
        self.photo_refs.clear()

        if not PIL_AVAILABLE:
            if CTK_AVAILABLE:
                ctk.CTkLabel(self.scrollable_frame,
                            text="PIL/Pillow not installed. Install with: pip install Pillow",
                            text_color="red").pack(pady=20)
            else:
                ttk.Label(self.scrollable_frame,
                         text="PIL/Pillow not installed. Install with: pip install Pillow").pack(pady=20)
            return

        if not self.filtered_files:
            if CTK_AVAILABLE:
                ctk.CTkLabel(self.scrollable_frame, text="No media files found").pack(pady=20)
            else:
                ttk.Label(self.scrollable_frame, text="No media files found").pack(pady=20)
            return

        # Calculate pagination
        start_idx = self.current_page * self.items_per_page
        end_idx = min(start_idx + self.items_per_page, len(self.filtered_files))
        page_files = self.filtered_files[start_idx:end_idx]

        total_pages = (len(self.filtered_files) + self.items_per_page - 1) // self.items_per_page

        # Update page label
        if CTK_AVAILABLE:
            self.page_label.configure(text=f"Page {self.current_page + 1} of {total_pages}")
            self.prev_btn.configure(state=tk.NORMAL if self.current_page > 0 else tk.DISABLED)
            self.next_btn.configure(state=tk.NORMAL if self.current_page < total_pages - 1 else tk.DISABLED)
        else:
            self.page_label.config(text=f"Page {self.current_page + 1} of {total_pages}")
            self.prev_btn.config(state=tk.NORMAL if self.current_page > 0 else tk.DISABLED)
            self.next_btn.config(state=tk.NORMAL if self.current_page < total_pages - 1 else tk.DISABLED)

        # Create thumbnail grid
        columns = 5
        for idx, file_path in enumerate(page_files):
            row = idx // columns
            col = idx % columns

            thumb_frame = self.create_thumbnail_frame(file_path, start_idx + idx)

            if CTK_AVAILABLE:
                thumb_frame.grid(row=row, column=col, padx=5, pady=5, sticky="nsew")
            else:
                thumb_frame.grid(row=row, column=col, padx=5, pady=5)

        # Configure grid weights
        for i in range(columns):
            self.scrollable_frame.columnconfigure(i, weight=1)

    def create_thumbnail_frame(self, file_path: Path, index: int):
        """Create a thumbnail frame for a media file."""
        is_video = file_path.suffix.lower() in self.SUPPORTED_VIDEOS

        if CTK_AVAILABLE:
            frame = ctk.CTkFrame(self.scrollable_frame, width=160, height=180)
            frame.pack_propagate(False)
        else:
            frame = ttk.Frame(self.scrollable_frame, width=160, height=180)

        # Load or create thumbnail
        thumb_image = self.get_thumbnail(file_path, is_video)

        if thumb_image:
            self.photo_refs.append(thumb_image)

            if CTK_AVAILABLE:
                img_label = ctk.CTkLabel(frame, image=thumb_image, text="")
            else:
                img_label = ttk.Label(frame, image=thumb_image)

            img_label.pack(pady=(5, 2))
            img_label.bind("<Button-1>", lambda e, p=file_path, i=index: self.show_preview(p, i))
            img_label.bind("<Double-Button-1>", lambda e, p=file_path: self.open_file(p))

        # File info
        name = file_path.name
        if len(name) > 20:
            name = name[:17] + "..."

        if CTK_AVAILABLE:
            name_label = ctk.CTkLabel(frame, text=name, font=ctk.CTkFont(size=10),
                                      wraplength=150)
            name_label.pack(pady=(0, 2))

            # Video indicator
            if is_video:
                ctk.CTkLabel(frame, text="▶ Video", font=ctk.CTkFont(size=9),
                            text_color="gray").pack()
        else:
            name_label = ttk.Label(frame, text=name, wraplength=150)
            name_label.pack(pady=(0, 2))

            if is_video:
                ttk.Label(frame, text="▶ Video").pack()

        # Bind click to frame as well
        frame.bind("<Button-1>", lambda e, p=file_path, i=index: self.show_preview(p, i))

        return frame

    def get_thumbnail(self, file_path: Path, is_video: bool = False) -> Optional[ImageTk.PhotoImage]:
        """Get or create thumbnail for a file."""
        cache_key = str(file_path)
        cached = self.thumbnail_cache.get(cache_key)
        if cached:
            return cached

        try:
            if is_video:
                # For videos, try to get a frame or use placeholder
                thumb = self.create_video_thumbnail(file_path)
            else:
                # Load image and create thumbnail
                with Image.open(file_path) as img:
                    img = ImageOps.exif_transpose(img)  # Handle rotation
                    img.thumbnail(self.THUMBNAIL_SIZE, Image.Resampling.LANCZOS)

                    # Create a square thumbnail with padding
                    thumb = Image.new('RGB', self.THUMBNAIL_SIZE, (40, 40, 40))
                    offset = ((self.THUMBNAIL_SIZE[0] - img.width) // 2,
                             (self.THUMBNAIL_SIZE[1] - img.height) // 2)
                    if img.mode == 'RGBA':
                        thumb.paste(img, offset, img)
                    else:
                        thumb.paste(img, offset)

            photo = ImageTk.PhotoImage(thumb)
            self.thumbnail_cache.put(cache_key, photo)
            return photo

        except Exception as e:
            # Return placeholder on error
            return self.create_placeholder()

    def create_video_thumbnail(self, file_path: Path) -> Image.Image:
        """Create a thumbnail for a video file."""
        # Try to use ffmpeg to extract a frame
        try:
            import tempfile
            with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as tmp:
                tmp_path = tmp.name

            # Try to extract frame at 1 second
            result = subprocess.run([
                'ffmpeg', '-i', str(file_path), '-ss', '00:00:01',
                '-vframes', '1', '-y', tmp_path
            ], capture_output=True, timeout=10)

            if result.returncode == 0 and Path(tmp_path).exists():
                with Image.open(tmp_path) as img:
                    img.thumbnail(self.THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
                    thumb = img.copy()
                os.unlink(tmp_path)

                # Add play button overlay
                thumb = self.add_play_overlay(thumb)
                return thumb

        except Exception:
            pass

        # Fallback: create video placeholder
        return self.create_video_placeholder()

    def create_video_placeholder(self) -> Image.Image:
        """Create a placeholder image for videos."""
        img = Image.new('RGB', self.THUMBNAIL_SIZE, (60, 60, 60))

        # Draw play button
        try:
            from PIL import ImageDraw
            draw = ImageDraw.Draw(img)
            # Triangle play button
            cx, cy = self.THUMBNAIL_SIZE[0] // 2, self.THUMBNAIL_SIZE[1] // 2
            points = [(cx - 20, cy - 25), (cx - 20, cy + 25), (cx + 25, cy)]
            draw.polygon(points, fill=(200, 200, 200))
        except Exception:
            pass

        return img

    def add_play_overlay(self, img: Image.Image) -> Image.Image:
        """Add a play button overlay to an image."""
        try:
            from PIL import ImageDraw
            draw = ImageDraw.Draw(img)
            # Semi-transparent circle
            cx, cy = img.width // 2, img.height // 2
            # Triangle play button
            points = [(cx - 10, cy - 15), (cx - 10, cy + 15), (cx + 15, cy)]
            draw.polygon(points, fill=(255, 255, 255, 200))
        except Exception:
            pass
        return img

    def create_placeholder(self) -> Optional[ImageTk.PhotoImage]:
        """Create a placeholder image."""
        try:
            img = Image.new('RGB', self.THUMBNAIL_SIZE, (80, 80, 80))
            return ImageTk.PhotoImage(img)
        except Exception:
            return None

    def show_preview(self, file_path: Path, index: int):
        """Show preview window for selected media."""
        self.current_index = index

        # Close existing preview window
        if self.preview_window and self.preview_window.winfo_exists():
            self.preview_window.destroy()

        # Create preview window
        if CTK_AVAILABLE:
            self.preview_window = ctk.CTkToplevel(self.parent)
            self.preview_window.title(f"Preview - {file_path.name}")
            self.preview_window.geometry("900x700")
            self.preview_window.configure(fg_color="#1a1a1a")
        else:
            self.preview_window = tk.Toplevel(self.parent)
            self.preview_window.title(f"Preview - {file_path.name}")
            self.preview_window.geometry("900x700")
            self.preview_window.configure(bg="#1a1a1a")

        is_video = file_path.suffix.lower() in self.SUPPORTED_VIDEOS

        # Navigation bar
        if CTK_AVAILABLE:
            nav_frame = ctk.CTkFrame(self.preview_window)
            nav_frame.pack(fill=tk.X, padx=10, pady=10)

            ctk.CTkButton(nav_frame, text="← Previous", width=100,
                         command=self.preview_previous).pack(side=tk.LEFT, padx=(0, 10))
            ctk.CTkButton(nav_frame, text="Next →", width=100,
                         command=self.preview_next).pack(side=tk.LEFT)

            self.preview_counter = ctk.CTkLabel(nav_frame,
                                                 text=f"{index + 1} / {len(self.filtered_files)}")
            self.preview_counter.pack(side=tk.LEFT, padx=20)

            ctk.CTkButton(nav_frame, text="Open in App", width=100,
                         command=lambda: self.open_file(file_path)).pack(side=tk.RIGHT, padx=(10, 0))
            ctk.CTkButton(nav_frame, text="Show in Folder", width=110,
                         command=lambda: self.show_in_folder(file_path)).pack(side=tk.RIGHT)
        else:
            nav_frame = ttk.Frame(self.preview_window)
            nav_frame.pack(fill=tk.X, padx=10, pady=10)

            ttk.Button(nav_frame, text="← Previous", command=self.preview_previous).pack(side=tk.LEFT, padx=(0, 10))
            ttk.Button(nav_frame, text="Next →", command=self.preview_next).pack(side=tk.LEFT)

            self.preview_counter = ttk.Label(nav_frame, text=f"{index + 1} / {len(self.filtered_files)}")
            self.preview_counter.pack(side=tk.LEFT, padx=20)

            ttk.Button(nav_frame, text="Open in App", command=lambda: self.open_file(file_path)).pack(side=tk.RIGHT)

        # Image/Video display area
        if CTK_AVAILABLE:
            display_frame = ctk.CTkFrame(self.preview_window, fg_color="#1a1a1a")
            display_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
        else:
            display_frame = ttk.Frame(self.preview_window)
            display_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        if is_video:
            # Video preview
            if CTK_AVAILABLE:
                video_frame = ctk.CTkFrame(display_frame)
                video_frame.pack(expand=True)

                ctk.CTkLabel(video_frame, text="🎬", font=ctk.CTkFont(size=80)).pack(pady=20)
                ctk.CTkLabel(video_frame, text=file_path.name,
                            font=ctk.CTkFont(size=14)).pack(pady=10)

                # Get video info
                file_size = file_path.stat().st_size / (1024 * 1024)
                ctk.CTkLabel(video_frame, text=f"Size: {file_size:.1f} MB",
                            text_color="gray").pack()

                ctk.CTkButton(video_frame, text="▶ Play Video", width=150,
                             command=lambda: self.open_file(file_path),
                             fg_color="green", hover_color="darkgreen").pack(pady=20)
            else:
                video_frame = ttk.Frame(display_frame)
                video_frame.pack(expand=True)

                ttk.Label(video_frame, text="🎬 Video File", font=('Helvetica', 24)).pack(pady=20)
                ttk.Label(video_frame, text=file_path.name).pack(pady=10)
                ttk.Button(video_frame, text="▶ Play Video",
                          command=lambda: self.open_file(file_path)).pack(pady=20)
        else:
            # Image preview
            self.display_preview_image(display_frame, file_path)

        # Info bar
        if CTK_AVAILABLE:
            info_frame = ctk.CTkFrame(self.preview_window)
            info_frame.pack(fill=tk.X, padx=10, pady=(0, 10))

            # Parse info from filename
            parts = file_path.parent.parts
            username = parts[-2] if len(parts) >= 2 else "Unknown"
            media_type = parts[-1] if len(parts) >= 1 else "Unknown"

            ctk.CTkLabel(info_frame, text=f"User: @{username}",
                        font=ctk.CTkFont(size=12)).pack(side=tk.LEFT, padx=10, pady=5)
            ctk.CTkLabel(info_frame, text=f"Type: {media_type}",
                        font=ctk.CTkFont(size=12)).pack(side=tk.LEFT, padx=10, pady=5)
            ctk.CTkLabel(info_frame, text=f"File: {file_path.name}",
                        font=ctk.CTkFont(size=12), text_color="gray").pack(side=tk.RIGHT, padx=10, pady=5)

        # Keyboard bindings
        self.preview_window.bind("<Left>", lambda e: self.preview_previous())
        self.preview_window.bind("<Right>", lambda e: self.preview_next())
        self.preview_window.bind("<Escape>", lambda e: self.preview_window.destroy())
        self.preview_window.bind("<Return>", lambda e: self.open_file(file_path))

        self.preview_window.focus_set()

    def display_preview_image(self, parent, file_path: Path):
        """Display image in preview window."""
        try:
            with Image.open(file_path) as img:
                img = ImageOps.exif_transpose(img)

                # Calculate size to fit in preview area while maintaining aspect ratio
                max_width, max_height = 850, 550
                ratio = min(max_width / img.width, max_height / img.height)

                if ratio < 1:
                    new_size = (int(img.width * ratio), int(img.height * ratio))
                    img = img.resize(new_size, Image.Resampling.LANCZOS)

                self.preview_photo = ImageTk.PhotoImage(img)

                if CTK_AVAILABLE:
                    label = ctk.CTkLabel(parent, image=self.preview_photo, text="")
                else:
                    label = ttk.Label(parent, image=self.preview_photo)

                label.pack(expand=True)

        except Exception as e:
            if CTK_AVAILABLE:
                ctk.CTkLabel(parent, text=f"Error loading image:\n{str(e)}",
                            text_color="red").pack(expand=True)
            else:
                ttk.Label(parent, text=f"Error loading image:\n{str(e)}").pack(expand=True)

    def preview_previous(self):
        """Show previous item in preview."""
        if self.current_index > 0:
            self.current_index -= 1
            file_path = self.filtered_files[self.current_index]
            self.show_preview(file_path, self.current_index)

    def preview_next(self):
        """Show next item in preview."""
        if self.current_index < len(self.filtered_files) - 1:
            self.current_index += 1
            file_path = self.filtered_files[self.current_index]
            self.show_preview(file_path, self.current_index)

    def prev_page(self):
        """Go to previous page of thumbnails."""
        if self.current_page > 0:
            self.current_page -= 1
            self.display_thumbnails()
            self.canvas.yview_moveto(0)

    def next_page(self):
        """Go to next page of thumbnails."""
        total_pages = (len(self.filtered_files) + self.items_per_page - 1) // self.items_per_page
        if self.current_page < total_pages - 1:
            self.current_page += 1
            self.display_thumbnails()
            self.canvas.yview_moveto(0)

    def update_stats(self, text: str):
        """Update the stats label."""
        if CTK_AVAILABLE:
            self.stats_label.configure(text=text)
        else:
            self.stats_label.config(text=text)

    def open_file(self, file_path: Path):
        """Open file with default application."""
        if sys.platform == 'darwin':
            subprocess.run(['open', str(file_path)])
        elif sys.platform == 'win32':
            os.startfile(str(file_path))
        else:
            subprocess.run(['xdg-open', str(file_path)])

    def show_in_folder(self, file_path: Path):
        """Show file in file explorer."""
        if sys.platform == 'darwin':
            subprocess.run(['open', '-R', str(file_path)])
        elif sys.platform == 'win32':
            subprocess.run(['explorer', '/select,', str(file_path)])
        else:
            subprocess.run(['xdg-open', str(file_path.parent)])

    def open_current_folder(self):
        """Open the output folder."""
        output_dir = self.get_output_dir()
        if output_dir and Path(output_dir).exists():
            if sys.platform == 'darwin':
                subprocess.run(['open', output_dir])
            elif sys.platform == 'win32':
                os.startfile(output_dir)
            else:
                subprocess.run(['xdg-open', output_dir])

    def start_slideshow(self):
        """Start a slideshow of images."""
        image_files = [f for f in self.filtered_files
                       if f.suffix.lower() in self.SUPPORTED_IMAGES]

        if not image_files:
            messagebox.showinfo("Slideshow", "No images to display")
            return

        self.slideshow_index = 0
        self.slideshow_files = image_files
        self.slideshow_running = True

        # Create slideshow window
        if CTK_AVAILABLE:
            self.slideshow_window = ctk.CTkToplevel(self.parent)
            self.slideshow_window.title("Slideshow")
            self.slideshow_window.attributes('-fullscreen', True)
            self.slideshow_window.configure(fg_color="black")
        else:
            self.slideshow_window = tk.Toplevel(self.parent)
            self.slideshow_window.title("Slideshow")
            self.slideshow_window.attributes('-fullscreen', True)
            self.slideshow_window.configure(bg="black")

        # Image label
        if CTK_AVAILABLE:
            self.slideshow_label = ctk.CTkLabel(self.slideshow_window, text="")
            self.slideshow_label.pack(expand=True)

            # Controls hint
            ctk.CTkLabel(self.slideshow_window,
                        text="← → Navigate | Space: Pause | Esc: Exit",
                        text_color="gray").pack(side=tk.BOTTOM, pady=10)
        else:
            self.slideshow_label = ttk.Label(self.slideshow_window)
            self.slideshow_label.pack(expand=True)

        # Keyboard bindings
        self.slideshow_window.bind("<Escape>", self.stop_slideshow)
        self.slideshow_window.bind("<space>", self.toggle_slideshow)
        self.slideshow_window.bind("<Left>", self.slideshow_prev)
        self.slideshow_window.bind("<Right>", self.slideshow_next)

        self.slideshow_window.focus_set()
        self.show_slideshow_image()
        self.advance_slideshow()

    def show_slideshow_image(self):
        """Display current slideshow image."""
        if not hasattr(self, 'slideshow_window') or not self.slideshow_window.winfo_exists():
            return

        file_path = self.slideshow_files[self.slideshow_index]

        try:
            with Image.open(file_path) as img:
                img = ImageOps.exif_transpose(img)

                # Get screen size
                screen_width = self.slideshow_window.winfo_screenwidth()
                screen_height = self.slideshow_window.winfo_screenheight()

                # Scale to fit screen
                ratio = min(screen_width / img.width, screen_height / img.height)
                if ratio < 1:
                    new_size = (int(img.width * ratio), int(img.height * ratio))
                    img = img.resize(new_size, Image.Resampling.LANCZOS)

                self.slideshow_photo = ImageTk.PhotoImage(img)

                if CTK_AVAILABLE:
                    self.slideshow_label.configure(image=self.slideshow_photo)
                else:
                    self.slideshow_label.configure(image=self.slideshow_photo)

        except Exception:
            pass

    def advance_slideshow(self):
        """Advance to next image in slideshow."""
        if not self.slideshow_running:
            return

        if not hasattr(self, 'slideshow_window') or not self.slideshow_window.winfo_exists():
            return

        self.slideshow_index = (self.slideshow_index + 1) % len(self.slideshow_files)
        self.show_slideshow_image()

        # Schedule next advance (3 seconds)
        self.slideshow_window.after(3000, self.advance_slideshow)

    def toggle_slideshow(self, event=None):
        """Pause/resume slideshow."""
        self.slideshow_running = not self.slideshow_running
        if self.slideshow_running:
            self.advance_slideshow()

    def slideshow_prev(self, event=None):
        """Go to previous slideshow image."""
        self.slideshow_index = (self.slideshow_index - 1) % len(self.slideshow_files)
        self.show_slideshow_image()

    def slideshow_next(self, event=None):
        """Go to next slideshow image."""
        self.slideshow_index = (self.slideshow_index + 1) % len(self.slideshow_files)
        self.show_slideshow_image()

    def stop_slideshow(self, event=None):
        """Stop the slideshow."""
        self.slideshow_running = False
        if hasattr(self, 'slideshow_window') and self.slideshow_window.winfo_exists():
            self.slideshow_window.destroy()


class InstagramBackupGUI:
    """Main GUI application for Instagram backup."""

    def __init__(self):
        self.root = ctk.CTk() if CTK_AVAILABLE else tk.Tk()
        self.root.title("Instagram Media Backup")
        self.root.geometry("1000x750")
        self.root.minsize(900, 650)

        # State variables
        self.backup_thread: Optional[threading.Thread] = None
        self.is_running = False
        self.should_stop = False
        self.log_queue = queue.Queue()
        self.stats = {'downloaded': 0, 'total': 0, 'current_file': ''}

        # Configure logging to use queue
        self.setup_logging()

        # Build the UI
        self.setup_ui()

        # Start log consumer
        self.consume_logs()

    def setup_logging(self):
        """Setup logging to redirect to GUI."""
        queue_handler = QueueHandler(self.log_queue)
        queue_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s', '%H:%M:%S'))
        logger.addHandler(queue_handler)

    def setup_ui(self):
        """Setup the main UI layout."""
        # Main container with padding
        if CTK_AVAILABLE:
            main_container = ctk.CTkFrame(self.root)
            main_container.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        else:
            main_container = ttk.Frame(self.root, padding=10)
            main_container.pack(fill=tk.BOTH, expand=True)

        # Title
        self.create_title(main_container)

        # Create notebook for tabs
        if CTK_AVAILABLE:
            self.tabview = ctk.CTkTabview(main_container)
            self.tabview.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
            self.tabview.add("Backup")
            self.tabview.add("Viewer")
            self.tabview.add("Settings")
            self.tabview.add("Help")
            backup_tab = self.tabview.tab("Backup")
            viewer_tab = self.tabview.tab("Viewer")
            settings_tab = self.tabview.tab("Settings")
            help_tab = self.tabview.tab("Help")
        else:
            self.notebook = ttk.Notebook(main_container)
            self.notebook.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
            backup_tab = ttk.Frame(self.notebook, padding=10)
            viewer_tab = ttk.Frame(self.notebook, padding=10)
            settings_tab = ttk.Frame(self.notebook, padding=10)
            help_tab = ttk.Frame(self.notebook, padding=10)
            self.notebook.add(backup_tab, text="Backup")
            self.notebook.add(viewer_tab, text="Viewer")
            self.notebook.add(settings_tab, text="Settings")
            self.notebook.add(help_tab, text="Help")

        # Setup each tab
        self.setup_backup_tab(backup_tab)
        self.setup_viewer_tab(viewer_tab)
        self.setup_settings_tab(settings_tab)
        self.setup_help_tab(help_tab)

    def create_title(self, parent):
        """Create the title header."""
        if CTK_AVAILABLE:
            title_frame = ctk.CTkFrame(parent, fg_color="transparent")
            title_frame.pack(fill=tk.X, pady=(0, 10))
            ctk.CTkLabel(
                title_frame,
                text="Instagram Media Backup",
                font=ctk.CTkFont(size=24, weight="bold")
            ).pack(side=tk.LEFT)
            ctk.CTkLabel(
                title_frame,
                text="Backup & view photos, videos, stories & reels",
                font=ctk.CTkFont(size=12),
                text_color="gray"
            ).pack(side=tk.LEFT, padx=(15, 0), pady=(8, 0))
        else:
            title_frame = ttk.Frame(parent)
            title_frame.pack(fill=tk.X, pady=(0, 10))
            ttk.Label(title_frame, text="Instagram Media Backup", font=('Helvetica', 18, 'bold')).pack(side=tk.LEFT)

    def setup_backup_tab(self, parent):
        """Setup the main backup tab."""
        # Create two-column layout
        if CTK_AVAILABLE:
            left_frame = ctk.CTkFrame(parent, fg_color="transparent")
            left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 5))
            right_frame = ctk.CTkFrame(parent, fg_color="transparent")
            right_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=(5, 0))
        else:
            left_frame = ttk.Frame(parent)
            left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 5))
            right_frame = ttk.Frame(parent)
            right_frame.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=(5, 0))

        # Left column - Input section
        self.setup_input_section(left_frame)

        # Right column - Log output
        self.setup_log_section(right_frame)

        # Bottom - Progress and controls
        self.setup_progress_section(parent)

    def setup_viewer_tab(self, parent):
        """Setup the media viewer tab."""
        self.media_viewer = MediaViewer(parent, self.get_output_dir)

    def get_output_dir(self) -> str:
        """Get the current output directory."""
        return self.output_entry.get().strip()

    def setup_input_section(self, parent):
        """Setup the input controls section."""
        # Authentication Frame
        if CTK_AVAILABLE:
            auth_frame = ctk.CTkFrame(parent)
            auth_frame.pack(fill=tk.X, pady=(0, 10))
            ctk.CTkLabel(auth_frame, text="Authentication", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=10, pady=(10, 5))
        else:
            auth_frame = ttk.LabelFrame(parent, text="Authentication", padding=10)
            auth_frame.pack(fill=tk.X, pady=(0, 10))

        auth_inner = ctk.CTkFrame(auth_frame, fg_color="transparent") if CTK_AVAILABLE else ttk.Frame(auth_frame)
        auth_inner.pack(fill=tk.X, padx=10, pady=(0, 10))

        # Session ID input
        if CTK_AVAILABLE:
            ctk.CTkLabel(auth_inner, text="Session ID:").pack(anchor=tk.W)
            self.session_entry = ctk.CTkEntry(auth_inner, placeholder_text="Enter your Instagram session ID", width=350)
            self.session_entry.pack(fill=tk.X, pady=(2, 5))
        else:
            ttk.Label(auth_inner, text="Session ID:").pack(anchor=tk.W)
            self.session_entry = ttk.Entry(auth_inner, width=50)
            self.session_entry.pack(fill=tk.X, pady=(2, 5))

        # Cookies file
        cookies_row = ctk.CTkFrame(auth_inner, fg_color="transparent") if CTK_AVAILABLE else ttk.Frame(auth_inner)
        cookies_row.pack(fill=tk.X, pady=(5, 0))

        if CTK_AVAILABLE:
            ctk.CTkLabel(cookies_row, text="Or Cookies File:").pack(anchor=tk.W)
            cookies_entry_frame = ctk.CTkFrame(cookies_row, fg_color="transparent")
            cookies_entry_frame.pack(fill=tk.X)
            self.cookies_entry = ctk.CTkEntry(cookies_entry_frame, placeholder_text="Path to cookies.json", width=280)
            self.cookies_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
            ctk.CTkButton(cookies_entry_frame, text="Browse", width=70, command=self.browse_cookies).pack(side=tk.RIGHT, padx=(5, 0))
        else:
            ttk.Label(cookies_row, text="Or Cookies File:").pack(anchor=tk.W)
            cookies_entry_frame = ttk.Frame(cookies_row)
            cookies_entry_frame.pack(fill=tk.X)
            self.cookies_entry = ttk.Entry(cookies_entry_frame, width=40)
            self.cookies_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
            ttk.Button(cookies_entry_frame, text="Browse", command=self.browse_cookies).pack(side=tk.RIGHT, padx=(5, 0))

        # Target User Frame
        if CTK_AVAILABLE:
            target_frame = ctk.CTkFrame(parent)
            target_frame.pack(fill=tk.X, pady=(0, 10))
            ctk.CTkLabel(target_frame, text="Target Account", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=10, pady=(10, 5))
        else:
            target_frame = ttk.LabelFrame(parent, text="Target Account", padding=10)
            target_frame.pack(fill=tk.X, pady=(0, 10))

        target_inner = ctk.CTkFrame(target_frame, fg_color="transparent") if CTK_AVAILABLE else ttk.Frame(target_frame)
        target_inner.pack(fill=tk.X, padx=10, pady=(0, 10))

        if CTK_AVAILABLE:
            ctk.CTkLabel(target_inner, text="Username:").pack(anchor=tk.W)
            self.username_entry = ctk.CTkEntry(target_inner, placeholder_text="e.g., natgeo", width=350)
            self.username_entry.pack(fill=tk.X, pady=(2, 0))
        else:
            ttk.Label(target_inner, text="Username:").pack(anchor=tk.W)
            self.username_entry = ttk.Entry(target_inner, width=50)
            self.username_entry.pack(fill=tk.X, pady=(2, 0))

        # Download Options Frame
        if CTK_AVAILABLE:
            options_frame = ctk.CTkFrame(parent)
            options_frame.pack(fill=tk.X, pady=(0, 10))
            ctk.CTkLabel(options_frame, text="Download Options", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=10, pady=(10, 5))
        else:
            options_frame = ttk.LabelFrame(parent, text="Download Options", padding=10)
            options_frame.pack(fill=tk.X, pady=(0, 10))

        options_inner = ctk.CTkFrame(options_frame, fg_color="transparent") if CTK_AVAILABLE else ttk.Frame(options_frame)
        options_inner.pack(fill=tk.X, padx=10, pady=(0, 10))

        # Checkboxes for content types
        self.var_posts = tk.BooleanVar(value=True)
        self.var_reels = tk.BooleanVar(value=True)
        self.var_stories = tk.BooleanVar(value=True)
        self.var_highlights = tk.BooleanVar(value=True)
        self.var_skip_existing = tk.BooleanVar(value=True)

        checkboxes_frame = ctk.CTkFrame(options_inner, fg_color="transparent") if CTK_AVAILABLE else ttk.Frame(options_inner)
        checkboxes_frame.pack(fill=tk.X)

        if CTK_AVAILABLE:
            ctk.CTkCheckBox(checkboxes_frame, text="Posts", variable=self.var_posts).grid(row=0, column=0, sticky=tk.W, padx=(0, 20), pady=2)
            ctk.CTkCheckBox(checkboxes_frame, text="Reels", variable=self.var_reels).grid(row=0, column=1, sticky=tk.W, padx=(0, 20), pady=2)
            ctk.CTkCheckBox(checkboxes_frame, text="Stories", variable=self.var_stories).grid(row=1, column=0, sticky=tk.W, padx=(0, 20), pady=2)
            ctk.CTkCheckBox(checkboxes_frame, text="Highlights", variable=self.var_highlights).grid(row=1, column=1, sticky=tk.W, padx=(0, 20), pady=2)
            ctk.CTkCheckBox(checkboxes_frame, text="Skip existing files", variable=self.var_skip_existing).grid(row=2, column=0, columnspan=2, sticky=tk.W, pady=(10, 2))
        else:
            ttk.Checkbutton(checkboxes_frame, text="Posts", variable=self.var_posts).grid(row=0, column=0, sticky=tk.W, padx=(0, 20), pady=2)
            ttk.Checkbutton(checkboxes_frame, text="Reels", variable=self.var_reels).grid(row=0, column=1, sticky=tk.W, padx=(0, 20), pady=2)
            ttk.Checkbutton(checkboxes_frame, text="Stories", variable=self.var_stories).grid(row=1, column=0, sticky=tk.W, padx=(0, 20), pady=2)
            ttk.Checkbutton(checkboxes_frame, text="Highlights", variable=self.var_highlights).grid(row=1, column=1, sticky=tk.W, padx=(0, 20), pady=2)
            ttk.Checkbutton(checkboxes_frame, text="Skip existing files", variable=self.var_skip_existing).grid(row=2, column=0, columnspan=2, sticky=tk.W, pady=(10, 2))

        # Max posts
        max_frame = ctk.CTkFrame(options_inner, fg_color="transparent") if CTK_AVAILABLE else ttk.Frame(options_inner)
        max_frame.pack(fill=tk.X, pady=(10, 0))

        if CTK_AVAILABLE:
            ctk.CTkLabel(max_frame, text="Max posts (0 = unlimited):").pack(side=tk.LEFT)
            self.max_posts_entry = ctk.CTkEntry(max_frame, width=80, placeholder_text="0")
            self.max_posts_entry.pack(side=tk.LEFT, padx=(10, 0))
            self.max_posts_entry.insert(0, "0")
        else:
            ttk.Label(max_frame, text="Max posts (0 = unlimited):").pack(side=tk.LEFT)
            self.max_posts_entry = ttk.Entry(max_frame, width=10)
            self.max_posts_entry.pack(side=tk.LEFT, padx=(10, 0))
            self.max_posts_entry.insert(0, "0")

        # Output Directory Frame
        if CTK_AVAILABLE:
            output_frame = ctk.CTkFrame(parent)
            output_frame.pack(fill=tk.X, pady=(0, 10))
            ctk.CTkLabel(output_frame, text="Output Directory", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=10, pady=(10, 5))
        else:
            output_frame = ttk.LabelFrame(parent, text="Output Directory", padding=10)
            output_frame.pack(fill=tk.X, pady=(0, 10))

        output_inner = ctk.CTkFrame(output_frame, fg_color="transparent") if CTK_AVAILABLE else ttk.Frame(output_frame)
        output_inner.pack(fill=tk.X, padx=10, pady=(0, 10))

        if CTK_AVAILABLE:
            output_entry_frame = ctk.CTkFrame(output_inner, fg_color="transparent")
            output_entry_frame.pack(fill=tk.X)
            self.output_entry = ctk.CTkEntry(output_entry_frame, placeholder_text="Select output directory", width=280)
            self.output_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self.output_entry.insert(0, str(Path.home() / "instagram_backup"))
            ctk.CTkButton(output_entry_frame, text="Browse", width=70, command=self.browse_output).pack(side=tk.RIGHT, padx=(5, 0))
        else:
            output_entry_frame = ttk.Frame(output_inner)
            output_entry_frame.pack(fill=tk.X)
            self.output_entry = ttk.Entry(output_entry_frame, width=40)
            self.output_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self.output_entry.insert(0, str(Path.home() / "instagram_backup"))
            ttk.Button(output_entry_frame, text="Browse", command=self.browse_output).pack(side=tk.RIGHT, padx=(5, 0))

    def setup_log_section(self, parent):
        """Setup the log output section."""
        if CTK_AVAILABLE:
            log_frame = ctk.CTkFrame(parent)
            log_frame.pack(fill=tk.BOTH, expand=True)
            ctk.CTkLabel(log_frame, text="Activity Log", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=10, pady=(10, 5))

            self.log_text = ctk.CTkTextbox(log_frame, width=400, height=300)
            self.log_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))
        else:
            log_frame = ttk.LabelFrame(parent, text="Activity Log", padding=10)
            log_frame.pack(fill=tk.BOTH, expand=True)

            self.log_text = scrolledtext.ScrolledText(log_frame, width=50, height=20, state=tk.DISABLED)
            self.log_text.pack(fill=tk.BOTH, expand=True)

    def setup_progress_section(self, parent):
        """Setup the progress bar and control buttons."""
        if CTK_AVAILABLE:
            progress_frame = ctk.CTkFrame(parent, fg_color="transparent")
            progress_frame.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))
        else:
            progress_frame = ttk.Frame(parent)
            progress_frame.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))

        # Status label
        if CTK_AVAILABLE:
            self.status_label = ctk.CTkLabel(progress_frame, text="Ready", font=ctk.CTkFont(size=12))
            self.status_label.pack(anchor=tk.W)
        else:
            self.status_label = ttk.Label(progress_frame, text="Ready")
            self.status_label.pack(anchor=tk.W)

        # Progress bar
        if CTK_AVAILABLE:
            self.progress_bar = ctk.CTkProgressBar(progress_frame, width=400)
            self.progress_bar.pack(fill=tk.X, pady=(5, 10))
            self.progress_bar.set(0)
        else:
            self.progress_var = tk.DoubleVar()
            self.progress_bar = ttk.Progressbar(progress_frame, variable=self.progress_var, maximum=100)
            self.progress_bar.pack(fill=tk.X, pady=(5, 10))

        # Control buttons
        if CTK_AVAILABLE:
            button_frame = ctk.CTkFrame(progress_frame, fg_color="transparent")
            button_frame.pack(fill=tk.X)

            self.start_button = ctk.CTkButton(button_frame, text="Start Backup", command=self.start_backup,
                                               fg_color="green", hover_color="darkgreen", width=150)
            self.start_button.pack(side=tk.LEFT, padx=(0, 10))

            self.stop_button = ctk.CTkButton(button_frame, text="Stop", command=self.stop_backup,
                                              fg_color="red", hover_color="darkred", width=100, state=tk.DISABLED)
            self.stop_button.pack(side=tk.LEFT, padx=(0, 10))

            self.open_folder_button = ctk.CTkButton(button_frame, text="Open Output Folder",
                                                     command=self.open_output_folder, width=150)
            self.open_folder_button.pack(side=tk.RIGHT)
        else:
            button_frame = ttk.Frame(progress_frame)
            button_frame.pack(fill=tk.X)

            self.start_button = ttk.Button(button_frame, text="Start Backup", command=self.start_backup)
            self.start_button.pack(side=tk.LEFT, padx=(0, 10))

            self.stop_button = ttk.Button(button_frame, text="Stop", command=self.stop_backup, state=tk.DISABLED)
            self.stop_button.pack(side=tk.LEFT, padx=(0, 10))

            self.open_folder_button = ttk.Button(button_frame, text="Open Output Folder", command=self.open_output_folder)
            self.open_folder_button.pack(side=tk.RIGHT)

    def setup_settings_tab(self, parent):
        """Setup the settings tab."""
        if CTK_AVAILABLE:
            settings_frame = ctk.CTkFrame(parent, fg_color="transparent")
            settings_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)
        else:
            settings_frame = ttk.Frame(parent)
            settings_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)

        # Delay setting
        if CTK_AVAILABLE:
            delay_frame = ctk.CTkFrame(settings_frame)
            delay_frame.pack(fill=tk.X, pady=(0, 15))
            ctk.CTkLabel(delay_frame, text="Download Settings", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=10, pady=(10, 10))

            delay_inner = ctk.CTkFrame(delay_frame, fg_color="transparent")
            delay_inner.pack(fill=tk.X, padx=10, pady=(0, 10))

            ctk.CTkLabel(delay_inner, text="Delay between downloads (seconds):").pack(anchor=tk.W)
            self.delay_entry = ctk.CTkEntry(delay_inner, width=100, placeholder_text="2.0")
            self.delay_entry.pack(anchor=tk.W, pady=(5, 0))
            self.delay_entry.insert(0, "2.0")

            ctk.CTkLabel(delay_inner, text="Higher values = slower but safer from rate limits",
                        text_color="gray", font=ctk.CTkFont(size=11)).pack(anchor=tk.W, pady=(5, 0))
        else:
            delay_frame = ttk.LabelFrame(settings_frame, text="Download Settings", padding=10)
            delay_frame.pack(fill=tk.X, pady=(0, 15))

            ttk.Label(delay_frame, text="Delay between downloads (seconds):").pack(anchor=tk.W)
            self.delay_entry = ttk.Entry(delay_frame, width=15)
            self.delay_entry.pack(anchor=tk.W, pady=(5, 0))
            self.delay_entry.insert(0, "2.0")

        # Appearance settings (only for customtkinter)
        if CTK_AVAILABLE:
            appearance_frame = ctk.CTkFrame(settings_frame)
            appearance_frame.pack(fill=tk.X, pady=(0, 15))
            ctk.CTkLabel(appearance_frame, text="Appearance", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=10, pady=(10, 10))

            appearance_inner = ctk.CTkFrame(appearance_frame, fg_color="transparent")
            appearance_inner.pack(fill=tk.X, padx=10, pady=(0, 10))

            ctk.CTkLabel(appearance_inner, text="Theme:").pack(anchor=tk.W)
            self.theme_var = tk.StringVar(value="dark")
            theme_menu = ctk.CTkOptionMenu(appearance_inner, values=["dark", "light", "system"],
                                           variable=self.theme_var, command=self.change_theme)
            theme_menu.pack(anchor=tk.W, pady=(5, 0))

        # Viewer settings
        if CTK_AVAILABLE:
            viewer_frame = ctk.CTkFrame(settings_frame)
            viewer_frame.pack(fill=tk.X, pady=(0, 15))
            ctk.CTkLabel(viewer_frame, text="Viewer Settings", font=ctk.CTkFont(size=14, weight="bold")).pack(anchor=tk.W, padx=10, pady=(10, 10))

            viewer_inner = ctk.CTkFrame(viewer_frame, fg_color="transparent")
            viewer_inner.pack(fill=tk.X, padx=10, pady=(0, 10))

            ctk.CTkLabel(viewer_inner, text="Thumbnail size:").pack(anchor=tk.W)
            self.thumb_size_var = tk.StringVar(value="Medium (150px)")
            thumb_menu = ctk.CTkOptionMenu(viewer_inner,
                                           values=["Small (100px)", "Medium (150px)", "Large (200px)"],
                                           variable=self.thumb_size_var)
            thumb_menu.pack(anchor=tk.W, pady=(5, 0))

    def setup_help_tab(self, parent):
        """Setup the help tab."""
        if CTK_AVAILABLE:
            help_frame = ctk.CTkFrame(parent, fg_color="transparent")
            help_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)

            # Scrollable frame for help content
            help_scroll = ctk.CTkScrollableFrame(help_frame)
            help_scroll.pack(fill=tk.BOTH, expand=True)

            help_text = """
How to Get Your Instagram Session ID

1. Open Instagram in your web browser and log in
2. Press F12 to open Developer Tools
3. Go to the "Application" tab (Chrome) or "Storage" tab (Firefox)
4. In the left sidebar, expand "Cookies" and click on "instagram.com"
5. Find the cookie named "sessionid"
6. Copy the value (it's a long string of letters and numbers)
7. Paste it in the "Session ID" field in this app

Note: Your session ID is sensitive - never share it with anyone!


Using a Cookies File

Alternatively, you can export all your Instagram cookies:
1. Install a browser extension like "EditThisCookie" or "Cookie-Editor"
2. Go to Instagram.com while logged in
3. Export cookies as JSON
4. Save the file and select it using the "Browse" button


What Can Be Downloaded

- Posts: All photos and videos from the profile grid
- Reels: Short-form video content
- Stories: Temporary 24-hour content (requires auth + following)
- Highlights: Saved story collections

Note: For stories, you must be authenticated AND following the account.


Using the Media Viewer

The Viewer tab lets you browse all downloaded media:
- Click "Refresh" to scan your output directory
- Filter by user or media type
- Click any thumbnail for a larger preview
- Use arrow keys to navigate in preview mode
- Double-click to open in your default app
- Start a slideshow with the "Slideshow" button

Keyboard shortcuts in preview:
- Left/Right arrows: Navigate between items
- Enter: Open in default app
- Escape: Close preview


Rate Limiting

Instagram may temporarily block requests if you download too fast.
If you get blocked:
1. Wait 15-30 minutes
2. Increase the delay in Settings
3. Try again with fewer items

Recommended delay: 2-3 seconds for normal use, 5+ seconds if having issues.
            """

            ctk.CTkLabel(help_scroll, text=help_text, justify=tk.LEFT, wraplength=600).pack(anchor=tk.W)
        else:
            help_frame = ttk.Frame(parent)
            help_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=20)

            help_text = scrolledtext.ScrolledText(help_frame, wrap=tk.WORD, width=70, height=25)
            help_text.pack(fill=tk.BOTH, expand=True)
            help_text.insert(tk.END, """
How to Get Your Instagram Session ID

1. Open Instagram in your web browser and log in
2. Press F12 to open Developer Tools
3. Go to the "Application" tab (Chrome) or "Storage" tab (Firefox)
4. In the left sidebar, expand "Cookies" and click on "instagram.com"
5. Find the cookie named "sessionid"
6. Copy the value (it's a long string of letters and numbers)
7. Paste it in the "Session ID" field in this app

Note: Your session ID is sensitive - never share it with anyone!

---

Using the Media Viewer

The Viewer tab lets you browse all downloaded media:
- Click "Refresh" to scan your output directory
- Filter by user or media type
- Click any thumbnail for a larger preview
- Double-click to open in your default app
            """)
            help_text.config(state=tk.DISABLED)

    def browse_cookies(self):
        """Open file dialog to select cookies file."""
        filename = filedialog.askopenfilename(
            title="Select Cookies File",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")]
        )
        if filename:
            if CTK_AVAILABLE:
                self.cookies_entry.delete(0, tk.END)
                self.cookies_entry.insert(0, filename)
            else:
                self.cookies_entry.delete(0, tk.END)
                self.cookies_entry.insert(0, filename)

    def browse_output(self):
        """Open folder dialog to select output directory."""
        folder = filedialog.askdirectory(title="Select Output Directory")
        if folder:
            if CTK_AVAILABLE:
                self.output_entry.delete(0, tk.END)
                self.output_entry.insert(0, folder)
            else:
                self.output_entry.delete(0, tk.END)
                self.output_entry.insert(0, folder)

    def open_output_folder(self):
        """Open the output folder in file explorer."""
        output_dir = self.output_entry.get()
        if output_dir and Path(output_dir).exists():
            if sys.platform == 'darwin':
                os.system(f'open "{output_dir}"')
            elif sys.platform == 'win32':
                os.startfile(output_dir)
            else:
                os.system(f'xdg-open "{output_dir}"')
        else:
            messagebox.showwarning("Warning", "Output directory does not exist yet.")

    def change_theme(self, theme: str):
        """Change the application theme."""
        if CTK_AVAILABLE:
            ctk.set_appearance_mode(theme)

    def log(self, message: str):
        """Add message to the log."""
        self.log_queue.put(message)

    def consume_logs(self):
        """Consume log messages from queue and display them."""
        try:
            while True:
                message = self.log_queue.get_nowait()
                if CTK_AVAILABLE:
                    self.log_text.insert(tk.END, message + "\n")
                    self.log_text.see(tk.END)
                else:
                    self.log_text.config(state=tk.NORMAL)
                    self.log_text.insert(tk.END, message + "\n")
                    self.log_text.see(tk.END)
                    self.log_text.config(state=tk.DISABLED)
        except queue.Empty:
            pass

        # Schedule next check
        self.root.after(100, self.consume_logs)

    def update_progress(self, current: int, total: int, status: str = ""):
        """Update the progress bar and status."""
        if total > 0:
            progress = current / total
            if CTK_AVAILABLE:
                self.progress_bar.set(progress)
            else:
                self.progress_var.set(progress * 100)

        if status:
            if CTK_AVAILABLE:
                self.status_label.configure(text=status)
            else:
                self.status_label.config(text=status)

    def validate_inputs(self) -> bool:
        """Validate user inputs before starting backup."""
        username = self.username_entry.get().strip()
        if not username:
            messagebox.showerror("Error", "Please enter a username to backup.")
            return False

        output_dir = self.output_entry.get().strip()
        if not output_dir:
            messagebox.showerror("Error", "Please select an output directory.")
            return False

        # Check at least one content type is selected
        if not any([self.var_posts.get(), self.var_reels.get(),
                    self.var_stories.get(), self.var_highlights.get()]):
            messagebox.showerror("Error", "Please select at least one content type to download.")
            return False

        return True

    def start_backup(self):
        """Start the backup process in a background thread."""
        if not self.validate_inputs():
            return

        self.is_running = True
        self.should_stop = False

        # Update UI state
        if CTK_AVAILABLE:
            self.start_button.configure(state=tk.DISABLED)
            self.stop_button.configure(state=tk.NORMAL)
        else:
            self.start_button.config(state=tk.DISABLED)
            self.stop_button.config(state=tk.NORMAL)

        # Clear log
        if CTK_AVAILABLE:
            self.log_text.delete("1.0", tk.END)
        else:
            self.log_text.config(state=tk.NORMAL)
            self.log_text.delete("1.0", tk.END)
            self.log_text.config(state=tk.DISABLED)

        # Start backup thread
        self.backup_thread = threading.Thread(target=self.run_backup, daemon=True)
        self.backup_thread.start()

    def stop_backup(self):
        """Signal the backup to stop."""
        self.should_stop = True
        self.update_progress(0, 1, "Stopping...")
        self.log("Stopping backup (will complete current download)...")

    def run_backup(self):
        """Run the backup process (called in background thread)."""
        try:
            username = self.username_entry.get().strip()
            output_dir = self.output_entry.get().strip()
            session_id = self.session_entry.get().strip() or None
            cookies_file = self.cookies_entry.get().strip() or None

            # Parse max posts
            try:
                max_posts = int(self.max_posts_entry.get().strip())
                if max_posts <= 0:
                    max_posts = None
            except ValueError:
                max_posts = None

            # Parse delay
            try:
                delay = float(self.delay_entry.get().strip())
            except ValueError:
                delay = 2.0

            self.log(f"Starting backup for @{username}")
            self.update_progress(0, 1, f"Initializing backup for @{username}...")

            # Create backup instance
            backup = InstagramBackup(
                output_dir=output_dir,
                session_id=session_id,
                cookies_file=cookies_file
            )

            # Inject stop check into the backup process
            original_download = backup.downloader.download_media

            def download_with_stop_check(*args, **kwargs):
                if self.should_stop:
                    return False
                return original_download(*args, **kwargs)

            backup.downloader.download_media = download_with_stop_check

            # Run backup
            backup.backup_user(
                username=username,
                include_posts=self.var_posts.get(),
                include_reels=self.var_reels.get(),
                include_stories=self.var_stories.get(),
                include_highlights=self.var_highlights.get(),
                max_posts=max_posts,
                skip_existing=self.var_skip_existing.get(),
                delay=delay
            )

            if self.should_stop:
                self.log("Backup stopped by user.")
                self.update_progress(0, 1, "Stopped")
            else:
                self.log("Backup completed successfully!")
                self.update_progress(1, 1, "Completed")

                # Refresh viewer
                self.root.after(0, self.media_viewer.refresh_media)

        except Exception as e:
            self.log(f"Error: {str(e)}")
            self.update_progress(0, 1, f"Error: {str(e)}")
            logger.exception("Backup error")

        finally:
            self.is_running = False
            self.root.after(0, self.reset_ui_state)

    def reset_ui_state(self):
        """Reset UI to ready state (called on main thread)."""
        if CTK_AVAILABLE:
            self.start_button.configure(state=tk.NORMAL)
            self.stop_button.configure(state=tk.DISABLED)
        else:
            self.start_button.config(state=tk.NORMAL)
            self.stop_button.config(state=tk.DISABLED)

    def run(self):
        """Start the GUI application."""
        self.root.mainloop()


def main():
    """Main entry point."""
    app = InstagramBackupGUI()
    app.run()


if __name__ == '__main__':
    main()
