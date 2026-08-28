# ponytail: runs the Vite dev server, not a static build behind nginx. This is an
# internal tool on the clinic's own network. Swap in `npm run build` + a static
# server if it ever gets exposed beyond that.
FROM node:22-slim
WORKDIR /app
COPY package.json ./
RUN npm install
COPY . .
EXPOSE 5173
CMD ["npm", "run", "dev"]
