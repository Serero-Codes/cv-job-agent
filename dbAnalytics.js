const { MongoClient, ObjectId } = require('mongodb');

let dbClient = null;
let applicationsCol = null;

const DAILY_MOTIVATIONS = [
  {
    quote: 'Every tailored application is a targeted pitch—quality and consistency beat volume every time.',
    focus: 'Focus on matching your strongest projects to the role requirements.',
  },
  {
    quote: 'Rejection is just redirection toward the team that actually needs what you build.',
    focus: 'Review your recent drafts and follow up on roles older than 7 days.',
  },
  {
    quote: 'Your skills in Backend, Cloud, and AI already solve real problems—let your CV show the impact.',
    focus: 'Highlight measurable outcomes like team leadership and hackathon wins.',
  },
  {
    quote: 'Small daily progress compounds into big career breakthroughs.',
    focus: 'Aim for 2–3 high-fit applications today and keep your momentum going.',
  },
  {
    quote: 'Great engineers are hired for how they think, communicate, and ship—not just buzzwords.',
    focus: 'Keep your cover email concise, direct, and confident.',
  },
  {
    quote: 'Consistency when nobody is watching is what lands the interview when it counts.',
    focus: 'Check your 14-day streak and keep the pipeline moving.',
  },
  {
    quote: 'You only need one strong "yes" to change your entire trajectory.',
    focus: 'Double-check your PDF links and submit your best match today.',
  },
];

function getDailyMotivation() {
  const now = new Date();
  const dayOfYear = Math.floor(
    (now - new Date(now.getFullYear(), 0, 0)) / (1000 * 60 * 60 * 24)
  );
  return DAILY_MOTIVATIONS[dayOfYear % DAILY_MOTIVATIONS.length];
}

async function getApplicationsCollection() {
  if (applicationsCol) return applicationsCol;
  const uri = process.env.MONGODB_URI;
  if (!uri) return null;

  if (!dbClient) {
    dbClient = new MongoClient(uri);
    await dbClient.connect();
    console.log('[MONGODB]: Connected to MongoDB Atlas');
  }
  const db = dbClient.db(process.env.MONGODB_DB_NAME || 'cv_job_agent');
  applicationsCol = db.collection('applications');
  await applicationsCol.createIndex({ createdAt: -1 });
  return applicationsCol;
}

async function logApplication(entry) {
  try {
    const col = await getApplicationsCollection();
    if (!col) return null;

    const result = await col.insertOne({
      roleTitle: entry.roleTitle || 'Unknown Role',
      companyName: entry.companyName || 'Unknown Company',
      recipientEmail: entry.recipientEmail || '',
      subject: entry.subject || '',
      selectedCvFile: entry.selectedCvFile || '',
      matchedKeywords: entry.matchedKeywords || [],
      draftId: entry.draftId || '',
      status: 'drafted',
      createdAt: new Date(),
    });
    return result.insertedId;
  } catch (err) {
    console.error('MongoDB Log Warning:', err);
    return null;
  }
}

function registerAnalyticsRoutes(app) {
  app.get('/api/analytics', async (req, res) => {
    try {
      const motivation = getDailyMotivation();
      const col = await getApplicationsCollection();

      if (!col) {
        return res.json({
          dbConnected: false,
          motivation,
          counts: { last7Days: 0, last14Days: 0, last30Days: 0, last60Days: 0, allTime: 0 },
          byTrack: [],
          recentApplications: [],
        });
      }

      const now = Date.now();
      const daysAgo = (d) => new Date(now - d * 24 * 60 * 60 * 1000);

      const [last7Days, last14Days, last30Days, last60Days, allTime, byTrack, recentApplications] =
        await Promise.all([
          col.countDocuments({ createdAt: { $gte: daysAgo(7) } }),
          col.countDocuments({ createdAt: { $gte: daysAgo(14) } }),
          col.countDocuments({ createdAt: { $gte: daysAgo(30) } }),
          col.countDocuments({ createdAt: { $gte: daysAgo(60) } }),
          col.countDocuments({}),
          col
            .aggregate([
              { $group: { _id: '$selectedCvFile', count: { $sum: 1 } } },
              { $sort: { count: -1 } },
            ])
            .toArray(),
          col.find({}).sort({ createdAt: -1 }).limit(10).toArray(),
        ]);

      res.json({
        dbConnected: true,
        motivation,
        counts: { last7Days, last14Days, last30Days, last60Days, allTime },
        byTrack: byTrack.map((t) => ({ cvFile: t._id || 'Unknown', count: t.count })),
        recentApplications: recentApplications.map((a) => ({
          id: a._id.toString(),
          roleTitle: a.roleTitle,
          companyName: a.companyName,
          recipientEmail: a.recipientEmail,
          selectedCvFile: a.selectedCvFile,
          status: a.status || 'drafted',
          createdAt: a.createdAt,
        })),
      });
    } catch (err) {
      console.error('Analytics Error:', err);
      res.status(500).json({ error: 'Failed to load application analytics.' });
    }
  });

  app.patch('/api/applications/:id/status', async (req, res) => {
    try {
      const col = await getApplicationsCollection();
      if (!col) return res.status(400).json({ error: 'MongoDB is not configured.' });

      const { status } = req.body;
      const nextStatus = status === 'submitted' ? 'submitted' : 'drafted';
      await col.updateOne(
        { _id: new ObjectId(req.params.id) },
        { $set: { status: nextStatus, updatedAt: new Date() } }
      );
      res.json({ ok: true, status: nextStatus });
    } catch (err) {
      console.error('Update Status Error:', err);
      res.status(500).json({ error: 'Failed to update application status.' });
    }
  });
}

module.exports = {
  logApplication,
  registerAnalyticsRoutes,
};