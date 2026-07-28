import type { Metadata } from "next";
import { Geist, Geist_Mono } from "next/font/google";
import { InternalTestBanner } from "./components/internal-test-banner";
import "./globals.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: "Clinic Admin Platform",
  description: "Development foundation — no business functionality yet.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className={`${geistSans.variable} ${geistMono.variable}`}>
      <body>
        <InternalTestBanner />
        {children}
      </body>
    </html>
  );
}
