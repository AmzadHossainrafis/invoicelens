import type { Metadata } from "next";
import Nav from "@/components/Nav";
import { SessionProvider } from "@/components/Session";
import "./globals.css";

export const metadata: Metadata = {
  title: "InvoiceLens",
  description: "AI-powered invoice extraction, validation and search",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <SessionProvider>
          <Nav />
          <main className="container">{children}</main>
        </SessionProvider>
      </body>
    </html>
  );
}
