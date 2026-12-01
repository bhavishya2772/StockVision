module.exports = {
  content: ["./index.html", "./app.js"],
  theme: {
    extend: {
      fontFamily: {
        sans: ['Inter', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'monospace'],
      },
      colors: {
        darkBase: '#07090e',
        darkSurface: '#0d111a',
        darkCard: '#111622',
        darkBorder: '#1c2333',
        emeraldAccent: '#10b981',
        roseAccent: '#f43f5e',
        cyanAccent: '#06b6d4',
      }
    }
  },
  plugins: [],
}
