import tkinter as tk
from tkinter import messagebox
import random

BOARD_WIDTH = 10
BOARD_HEIGHT = 20
CELL_SIZE = 30
PREVIEW_SIZE = 25

SHAPES = {
    "I": [[1,1,1,1]],
    "O": [[1,1],[1,1]],
    "T": [[0,1,0],[1,1,1]],
    "S": [[0,1,1],[1,1,0]],
    "Z": [[1,1,0],[0,1,1]],
    "J": [[1,0,0],[1,1,1]],
    "L": [[0,0,1],[1,1,1]],
}

COLORS = {
    "I": "#00f0f0",
    "O": "#f0f000",
    "T": "#a000f0",
    "S": "#00f000",
    "Z": "#f00000",
    "J": "#0000f0",
    "L": "#f0a000",
}

class Tetris:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Tetris Smoke")
        self.root.resizable(False, False)
        self.board = [[None for _ in range(BOARD_WIDTH)] for _ in range(BOARD_HEIGHT)]
        self.score = 0
        self.lines_cleared = 0
        self.game_over = False
        self.paused = False
        self.current_piece = None
        self.current_shape = None
        self.current_color = None
        self.piece_x = 0
        self.piece_y = 0
        self.next_piece = None
        self.next_shape = None
        self.next_color = None
        self._build_ui()
        self._bind_keys()
        self._new_game()

    def _build_ui(self):
        main_frame = tk.Frame(self.root, bg="#222222")
        main_frame.pack(padx=10, pady=10)
        self.canvas = tk.Canvas(
            main_frame,
            width=BOARD_WIDTH * CELL_SIZE,
            height=BOARD_HEIGHT * CELL_SIZE,
            bg="#111111",
            highlightthickness=0,
        )
        self.canvas.grid(row=0, column=0, rowspan=4)
        side = tk.Frame(main_frame, bg="#222222")
        side.grid(row=0, column=1, padx=(15, 0), sticky="n")
        tk.Label(
            side, text="NEXT", fg="white", bg="#222222",
            font=("Arial", 12, "bold")
        ).pack(pady=(0, 5))
        self.preview_canvas = tk.Canvas(
            side,
            width=4 * PREVIEW_SIZE,
            height=4 * PREVIEW_SIZE,
            bg="#111111",
            highlightthickness=0,
        )
        self.preview_canvas.pack()
        tk.Label(
            side, text="SCORE", fg="white", bg="#222222",
            font=("Arial", 12, "bold")
        ).pack(pady=(15, 5))
        self.score_label = tk.Label(
            side, text="0", fg="#00ff00", bg="#222222",
            font=("Arial", 18, "bold")
        )
        self.score_label.pack()
        tk.Label(
            side, text="LINES", fg="white", bg="#222222",
            font=("Arial", 12, "bold")
        ).pack(pady=(15, 5))
        self.lines_label = tk.Label(
            side, text="0", fg="#00ff00", bg="#222222",
            font=("Arial", 18, "bold")
        )
        self.lines_label.pack()
        btn_frame = tk.Frame(side, bg="#222222")
        btn_frame.pack(pady=(20, 0))
        tk.Button(
            btn_frame, text="New Game", command=self._new_game, width=10
        ).pack(pady=3)
        tk.Button(
            btn_frame, text="Pause", command=self._toggle_pause, width=10
        ).pack(pady=3)
        tk.Button(
            btn_frame, text="Quit", command=self.root.quit, width=10
        ).pack(pady=3)
        tk.Label(side, text="", bg="#222222").pack(pady=(10, 0))
        for txt in ("\u2190 \u2192 : move", "\u2191 : rotate",
                     "\u2193 : soft drop", "Space : hard drop", "P : pause"):
            tk.Label(
                side, text=txt, fg="#aaaaaa", bg="#222222",
                font=("Arial", 9)
            ).pack(anchor="w")

    def _bind_keys(self):
        self.root.bind("<Left>", lambda e: self._move(-1))
        self.root.bind("<Right>", lambda e: self._move(1))
        self.root.bind("<Down>", lambda e: self._soft_drop())
        self.root.bind("<Up>", lambda e: self._rotate())
        self.root.bind("<space>", lambda e: self._hard_drop())
        self.root.bind("<p>", lambda e: self._toggle_pause())
        self.root.bind("<P>", lambda e: self._toggle_pause())

    def _new_game(self):
        self.board = [[None for _ in range(BOARD_WIDTH)] for _ in range(BOARD_HEIGHT)]
        self.score = 0
        self.lines_cleared = 0
        self.game_over = False
        self.paused = False
        self._update_score()
        self.next_shape = random.choice(list(SHAPES.keys()))
        self.next_color = COLORS[self.next_shape]
        self.next_piece = SHAPES[self.next_shape]
        self._spawn_piece()
        self._draw_board()
        self._draw_preview()
        self._tick()

    def _spawn_piece(self):
        self.current_shape = self.next_shape
        self.current_color = self.next_color
        self.current_piece = self.next_piece
        self.next_shape = random.choice(list(SHAPES.keys()))
        self.next_color = COLORS[self.next_shape]
        self.next_piece = SHAPES[self.next_shape]
        self.piece_x = BOARD_WIDTH // 2 - len(self.current_piece[0]) // 2
        self.piece_y = 0
        if self._collides(self.current_piece, self.piece_x, self.piece_y):
            self.game_over = True
            self._draw_board()
            messagebox.showinfo("Game Over", f"Final Score: {self.score}")

    def _collides(self, shape, px, py):
        for y, row in enumerate(shape):
            for x, cell in enumerate(row):
                if cell:
                    bx = px + x
                    by = py + y
                    if bx < 0 or bx >= BOARD_WIDTH or by >= BOARD_HEIGHT:
                        return True
                    if by >= 0 and self.board[by][bx] is not None:
                        return True
        return False

    def _move(self, dx):
        if self.game_over or self.paused:
            return
        if not self._collides(self.current_piece, self.piece_x + dx, self.piece_y):
            self.piece_x += dx
            self._draw_board()

    def _rotate(self):
        if self.game_over or self.paused:
            return
        rotated = list(zip(*reversed(self.current_piece)))
        rotated = [list(row) for row in rotated]
        if not self._collides(rotated, self.piece_x, self.piece_y):
            self.current_piece = rotated
            self._draw_board()

    def _soft_drop(self):
        if self.game_over or self.paused:
            return
        if not self._collides(self.current_piece, self.piece_x, self.piece_y + 1):
            self.piece_y += 1
            self._draw_board()

    def _hard_drop(self):
        if self.game_over or self.paused:
            return
        while not self._collides(self.current_piece, self.piece_x, self.piece_y + 1):
            self.piece_y += 1
        self._lock_piece()

    def _lock_piece(self):
        for y, row in enumerate(self.current_piece):
            for x, cell in enumerate(row):
                if cell:
                    by = self.piece_y + y
                    bx = self.piece_x + x
                    if by >= 0:
                        self.board[by][bx] = self.current_color
        self._clear_lines()
        self._spawn_piece()
        self._draw_board()
        self._draw_preview()

    def _clear_lines(self):
        new_board = []
        cleared = 0
        for row in self.board:
            if all(cell is not None for cell in row):
                cleared += 1
            else:
                new_board.append(row)
        for _ in range(cleared):
            new_board.insert(0, [None for _ in range(BOARD_WIDTH)])
        self.board = new_board
        if cleared:
            self.lines_cleared += cleared
            self.score += cleared * cleared * 100
            self._update_score()

    def _update_score(self):
        self.score_label.config(text=str(self.score))
        self.lines_label.config(text=str(self.lines_cleared))

    def _draw_board(self):
        self.canvas.delete("all")
        for y in range(BOARD_HEIGHT):
            for x in range(BOARD_WIDTH):
                color = self.board[y][x]
                if color:
                    self._draw_cell(self.canvas, x, y, color, CELL_SIZE)
        if self.current_piece and not self.game_over:
            for y, row in enumerate(self.current_piece):
                for x, cell in enumerate(row):
                    if cell:
                        self._draw_cell(
                            self.canvas,
                            self.piece_x + x,
                            self.piece_y + y,
                            self.current_color,
                            CELL_SIZE,
                        )

    def _draw_preview(self):
        self.preview_canvas.delete("all")
        if self.next_piece:
            shape = self.next_piece
            color = self.next_color
            ox = (4 - len(shape[0])) // 2
            oy = (4 - len(shape)) // 2
            for y, row in enumerate(shape):
                for x, cell in enumerate(row):
                    if cell:
                        self._draw_cell(
                            self.preview_canvas, ox + x, oy + y, color, PREVIEW_SIZE
                        )

    def _draw_cell(self, canvas, x, y, color, size):
        x1 = x * size + 1
        y1 = y * size + 1
        x2 = x1 + size - 2
        y2 = y1 + size - 2
        canvas.create_rectangle(
            x1, y1, x2, y2, fill=color, outline="#333333", width=1
        )
        canvas.create_line(x1 + 2, y1 + 2, x1 + 2, y2 - 2, fill="#ffffff", width=1)
        canvas.create_line(x1 + 2, y1 + 2, x2 - 2, y1 + 2, fill="#ffffff", width=1)

    def _toggle_pause(self):
        if self.game_over:
            return
        self.paused = not self.paused
        if not self.paused:
            self._tick()

    def _tick(self):
        if self.game_over or self.paused:
            return
        if not self._collides(self.current_piece, self.piece_x, self.piece_y + 1):
            self.piece_y += 1
            self._draw_board()
            speed = max(100, 800 - self.lines_cleared * 30)
            self.root.after(speed, self._tick)
        else:
            self._lock_piece()
            if not self.game_over:
                self._tick()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    game = Tetris()
    game.run()
